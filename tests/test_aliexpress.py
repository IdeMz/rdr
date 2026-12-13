import hashlib
import json
import time
from datetime import date

import pytest
import requests

import aliexpress as ax
import feed

TODAY = date(2026, 11, 12)
KEY, SECRET, TRACK = "appkey123", "supersecret456", "mitracking"


class FakeResp:
    def __init__(self, data):
        self.data = data

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


def product(pid, price, **kw):
    base = {"product_id": pid, "product_title": f"Producto {pid} auriculares", "target_sale_price": str(price),
            "target_original_price": str(price * 2), "promotion_link": f"https://s.click/{pid}",
            "product_main_image_url": "https://img/x.jpg", "evaluate_rate": "94.5%", "lastest_volume": "1200",
            "second_level_category_name": "Audio"}
    base.update(kw)
    return base


def ok(method, products):
    return {method.replace(".", "_") + "_response": {"resp_result": {"resp_code": 200, "resp_msg": "ok",
            "result": {"products": {"product": products}}}}}


def poster(products_by_call=None, error_for=None, calls=None):
    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        if calls is not None:
            calls.append(merged)
        method = merged["method"]
        if error_for and error_for(merged):
            return FakeResp({"error_response": {"code": "IllegalParam", "msg": "bad"}})
        return FakeResp(ok(method, (products_by_call or [product("1", 10.0)])))
    return post


# ---------------------------------------------------------------- firma y llamada

def test_sign_is_md5_with_the_secret_around_the_sorted_pairs_uppercase():
    params = {"b": "2", "a": "1", "method": "m"}
    expected = hashlib.md5(b"seca1b2methodmsec").hexdigest().upper()
    assert ax.sign(params, "sec") == expected


def test_call_puts_system_params_in_the_url_and_query_params_in_the_body_and_signs_everything():
    seen = {}

    def post(url, params=None, data=None, timeout=None):
        seen.update(url=url, params=dict(params), data=dict(data))
        return FakeResp(ok(ax.HOT_METHOD, [product("1", 10.0)]))
    ax.call(ax.HOT_METHOD, {"keywords": "tv", "page_no": 1, "x": None, "y": ""}, KEY, SECRET,
            post=post, now=lambda: 1700000000.5)
    sysp, body = seen["params"], seen["data"]
    assert seen["url"] == ax.ENDPOINT and body == {"keywords": "tv", "page_no": "1"}
    assert sysp["app_key"] == KEY and sysp["timestamp"] == "1700000000500" and sysp["sign_method"] == "md5"
    assert sysp["v"] == "2.0" and sysp["format"] == "json" and sysp["method"] == ax.HOT_METHOD
    signed = {k: v for k, v in sysp.items() if k != "sign"} | body
    assert sysp["sign"] == ax.sign(signed, SECRET)
    assert SECRET not in json.dumps([sysp, body])


def test_call_raises_api_error_on_error_response_bad_code_and_network_problems():
    with pytest.raises(ax.ApiError, match="IllegalParam"):
        ax.call(ax.HOT_METHOD, {}, KEY, SECRET, post=poster(error_for=lambda d: True))
    bad = {"aliexpress_affiliate_hotproduct_query_response": {"resp_result": {"resp_code": 405, "resp_msg": "nope"}}}
    with pytest.raises(ax.ApiError, match="405"):
        ax.call(ax.HOT_METHOD, {}, KEY, SECRET, post=lambda *a, **k: FakeResp(bad))
    with pytest.raises(ax.ApiError):
        ax.call(ax.HOT_METHOD, {}, KEY, SECRET, post=lambda *a, **k: FakeResp(ValueError("no json")))

    def boom(*a, **k):
        raise requests.ConnectionError("sin red")
    with pytest.raises(ax.ApiError, match="ConnectionError"):
        ax.call(ax.HOT_METHOD, {}, KEY, SECRET, post=boom)


# ---------------------------------------------------------------- lectura de productos

def test_find_products_looks_through_nested_structures():
    p = [product("1", 10.0)]
    assert ax.find_products(ok(ax.HOT_METHOD, p)) == p
    assert ax.find_products({"a": {"b": {"products": p}}}) == p
    assert ax.find_products({"result": {"products": {"product": []}}}) == []
    assert ax.find_products("nada") == []


def test_item_from_converts_fields_and_rejects_unusable_products():
    item = ax.item_from(product("77", "12.50", ship_to_days="3", target_original_price="25.00"))
    assert item["id"] == "77" and item["price"] == 12.5 and item["rrp"] == 25.0 and item["ship_days"] == 3
    assert item["rating"] == 94.5 and item["reviews"] == 1200 and item["link"] == "https://s.click/77"
    assert item["foreign"] is False and item["stock"] is None
    assert ax.item_from(product("78", 9.0, ship_to_days=None))["ship_days"] is None
    assert ax.item_from(product("", 9.0)) is None
    assert ax.item_from(product("79", "abc")) is None
    assert ax.item_from(product("80", "1.299,99"))["price"] == 1299.99


def test_origin_is_read_from_any_shipping_origin_field():
    assert ax.item_from(product("1", 9.0, ship_from_country="ES"))["from_europe"] is True
    assert ax.item_from(product("2", 9.0, ship_from="China"))["from_europe"] is False
    assert ax.item_from(product("5", 9.0, ship_from_country="PL"))["from_europe"] is True
    assert ax.item_from(product("6", 9.0, ship_from_country="Germany"))["from_europe"] is True
    assert ax.item_from(product("3", 9.0, warehouse="Spain"))["from_europe"] is True
    unknown = ax.item_from(product("4", 9.0))
    assert unknown["from_europe"] is None and unknown["ship_from"] is None


def test_keywords_come_from_the_channel_search_urls(tmp_path):
    ch = tmp_path / "c.json"
    ch.write_text(json.dumps({"categories": [{"url": "/s?k=smartphone+libre"}, {"url": "/s?k=auriculares%20bluetooth"},
                                             {"url": "/s?k=smartphone+libre"}, {"url": "/sin-busqueda"}]}))
    assert ax.keywords_from_channel(ch) == ["smartphone libre", "auriculares bluetooth"]
    assert ax.keywords_from_channel(tmp_path / "no.json") == []


# ---------------------------------------------------------------- recogida

def test_gather_queries_each_keyword_without_the_useless_delivery_filter_and_dedupes():
    calls = []
    items, stats = ax.gather(KEY, SECRET, TRACK, ["tv", "movil"], post=poster([product("1", 10.0)], calls=calls),
                             sleep=lambda s: None)
    assert list(items) == ["1"] and stats["llamadas"] == ax.GLOBAL_PAGES + 2 and stats["errores"] == 0
    assert calls[0]["ship_to_country"] == "ES" and calls[0]["target_currency"] == "EUR"
    assert calls[0]["tracking_id"] == TRACK and calls[0]["sign_method"] == "md5"
    assert calls[0]["method"] == ax.SEARCH_METHOD and "delivery_days" not in calls[0]   # no filtra: no se pide
    assert [c["keywords"] for c in calls] == ["tv", "movil"]


def test_gather_survives_isolated_errors_but_gives_up_after_several_in_a_row():
    state = {"n": 0}

    def flaky(data):
        state["n"] += 1
        return state["n"] == 2
    items, stats = ax.gather(KEY, SECRET, TRACK, ["a", "b"], post=poster(error_for=flaky), sleep=lambda s: None)
    assert stats["errores"] == 1 and items

    items, stats = ax.gather(KEY, SECRET, TRACK, ["a"] * 10, post=poster(error_for=lambda d: True), sleep=lambda s: None)
    assert items == {} and stats["errores"] == ax.MAX_ERRORS and stats["llamadas"] == ax.MAX_ERRORS


def test_probe_compares_variants_by_product_ids_and_hides_secrets():
    calls = []

    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        calls.append(merged)
        rows = [product("1", 12.0), product("2", 14.0)]
        if merged.get("delivery_days") == "1":           # este filtro "funciona" en la prueba
            rows = rows[:1]
        if not merged.get("min_sale_price"):
            rows = rows + [product("3", 5.0)]
        if merged["method"] == ax.DETAIL_METHOD:
            rows = [product("1", 12.0, ship_from_country="PL")]
        return FakeResp(ok(merged["method"], rows))
    out = ax.probe(KEY, SECRET, TRACK, "tv", post=post, sleep=lambda s: None)
    main = out["busqueda_actual"]
    assert main["ok"] and main["ids"] == ["1", "2"] and main["precios"] == ["12.0", "14.0"]
    assert "promotion_link" not in main["sample"][0] and "delivery_days" not in main["params"]
    assert out["sin_ningun_filtro"]["ids"] == ["1", "2", "3"]
    assert out["entrega_5_dias"]["params"]["delivery_days"] == "5"
    summary = out["resumen"]
    assert summary["entrega_5_dias_igual_que_sin_filtro"] is True       # no cambia nada
    assert summary["entrega_1_dia_igual_que_sin_filtro"] is False       # este si cambia
    detail = out["detalle_de_producto"]
    assert detail["ok"] and "ship_from_country" in detail["fields"]
    assert [c for c in calls if c["method"] == ax.DETAIL_METHOD][0]["product_ids"] == "1,2"
    text = json.dumps(out)
    assert SECRET not in text and KEY not in text and TRACK not in text


def test_empty_multiword_phrases_are_retried_with_their_first_word():
    seen = []

    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        seen.append(merged.get("keywords"))
        if merged.get("keywords") in ("smartphone libre", "crema facial"):
            return FakeResp(ok(merged["method"], []))
        return FakeResp(ok(merged["method"], [product(merged["keywords"], 20.0)]))
    items, stats = ax.gather(KEY, SECRET, TRACK, ["smartphone libre", "portatil", "crema facial"], post=post,
                             sleep=lambda s: None)
    assert seen == ["smartphone libre", "portatil", "crema facial", "smartphone", "crema"]
    assert stats["consultas"]["smartphone"] == 1 and stats["consultas"]["smartphone libre"] == 0
    assert set(items) == {"portatil", "smartphone", "crema"}


def test_product_detail_waits_and_retries_once_when_the_api_limits_the_frequency():
    sleeps, state = [], {"n": 0}

    def post(url, params=None, data=None, timeout=None):
        state["n"] += 1
        if state["n"] == 1:
            return FakeResp({"error_response": {"code": "ApiCallLimit", "msg": "Api access frequency exceeds the limit"}})
        return FakeResp(ok(ax.DETAIL_METHOD, [product("1", 12.0, ship_from_country="PL")]))
    out = ax.product_detail(["1", "2"], KEY, SECRET, TRACK, post, time.time, sleep=sleeps.append)
    assert out["ok"] and "ship_from_country" in out["fields"] and state["n"] == 2
    assert sleeps == [2.0, 5.0]
    # otro error no se reintenta, y sin productos no se llama a la API
    out = ax.product_detail(["1"], KEY, SECRET, TRACK, poster(error_for=lambda d: True), time.time, sleep=lambda s: None)
    assert out["ok"] is False and "IllegalParam" in out["error"]
    assert ax.product_detail([], KEY, SECRET, TRACK, poster(), time.time, sleep=lambda s: None)["ok"] is False


def test_probe_words_pick_the_richest_keyword_and_the_first_empty_one():
    assert ax.probe_words(["a", "b", "c", "d"], {"a": 0, "b": 5, "c": 50, "d": 0}) == ("c", "a")
    assert ax.probe_words(["a"], {"a": 3}) == ("a", "")
    assert ax.probe_words([], {}) == ("", "")


def test_report_filters_out_few_sales_and_low_rating(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    for n, price in enumerate([40.0] * 5 + [28.0]):
        day = date(2026, 11, 9 + n)
        batch = [product("1", price, product_title="Auriculares Xiaomi Redmi Buds"),
                 product("2", price, product_title="Altavoz Anker Soundcore Mini", lastest_volume="3"),
                 product("3", price, product_title="Cargador Baseus GaN 65W rapido", evaluate_rate="80.0%"),
                 product("4", price, product_title="Teclado Logitech MX Keys Mini", evaluate_rate=None)]
        ax.run(creds, tmp_path, ch, day, 8, post=poster(batch), sleep=lambda s: None)
    data = json.loads((tmp_path / ax.PICKS_FILE).read_text())
    assert [c["id"] for c in data["candidates"]] == ["1"]
    assert data["stats"]["pocas ventas"] == 1 and data["stats"]["valoracion baja"] == 2


def test_collection_asks_for_the_minimum_price_in_cents():
    calls = []
    ax.gather(KEY, SECRET, TRACK, ["tv"], post=poster([product("1", 10.0)], calls=calls), sleep=lambda s: None)
    assert calls[0]["min_sale_price"] == ax.MIN_PRICE_CENTS == "1000"


# ---------------------------------------------------------------- recogida diaria completa

def channel_file(tmp_path):
    ch = tmp_path / "ch.json"
    ch.write_text(json.dumps({"categories": [{"url": "/s?k=auriculares"}]}))
    return ch


def test_run_waits_for_the_hour_and_collects_once_a_day(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    calls = []
    post = poster([product("1", 10.0)], calls=calls)
    assert "a partir de las" in ax.run(creds, tmp_path, ch, TODAY, 5, post=post, sleep=lambda s: None)
    assert calls == []
    text = ax.run(creds, tmp_path, ch, TODAY, 7, post=post, sleep=lambda s: None)
    assert text.startswith("aliexpress: 1 productos") and "1 nuevos" in text
    n = len(calls)
    assert "ya recogidos" in ax.run(creds, tmp_path, ch, TODAY, 9, post=post, sleep=lambda s: None)
    assert len(calls) == n                                      # sin llamadas nuevas el mismo dia
    hist = feed.load_history(tmp_path / ax.HIST_FILE)
    assert hist["p"]["1"][1:] == [feed.day_no(TODAY), 10.0] and hist["updated"] == "2026-11-12"
    assert json.loads((tmp_path / ax.PROBE_FILE).read_text())["day"] == "2026-11-12"
    assert json.loads((tmp_path / ax.PICKS_FILE).read_text())["mode"] == "informe"


def test_run_with_no_products_writes_nothing_and_retries(tmp_path):
    text = ax.run((KEY, SECRET, TRACK), tmp_path, channel_file(tmp_path), TODAY, 8,
                  post=poster(error_for=lambda d: True), sleep=lambda s: None)
    assert "sin productos" in text and "se reintenta" in text
    assert not (tmp_path / ax.HIST_FILE).exists()
    status = json.loads((tmp_path / ax.STATUS_FILE).read_text())
    assert status["errores"] == 1 and status["muestra_de_errores"] == ["IllegalParam: bad"]
    assert SECRET not in json.dumps(status) and KEY not in json.dumps(status)
    before = (tmp_path / ax.STATUS_FILE).stat().st_mtime_ns
    ax.run((KEY, SECRET, TRACK), tmp_path, channel_file(tmp_path), TODAY, 8, post=poster(error_for=lambda d: True),
           sleep=lambda s: None)
    assert (tmp_path / ax.STATUS_FILE).stat().st_mtime_ns == before      # igual que antes: no se reescribe


def test_report_finds_a_real_drop_with_the_lower_price_floor(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    for n, price in enumerate([20.0] * 5 + [14.0]):
        day = date(2026, 11, 9 + n)
        ax.run(creds, tmp_path, ch, day, 8, post=poster([product("1", price), product("2", 8.0)]), sleep=lambda s: None)
    data = json.loads((tmp_path / ax.PICKS_FILE).read_text())
    assert [c["id"] for c in data["candidates"]] == ["1"] and data["candidates"][0]["drop"] == 30
    assert data["stats"]["precio sin cambios"] == 1                # el de 8 EUR no ha bajado nunca


def test_report_drops_products_shipped_from_abroad_and_keeps_unknown_origin(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    for n, price in enumerate([20.0] * 5 + [14.0]):
        day = date(2026, 11, 9 + n)
        batch = [product("1", price, ship_from_country="ES", product_title="Auriculares Xiaomi Redmi Buds"),
                 product("2", price, ship_from_country="CN", product_title="Altavoz Anker Soundcore Mini"),
                 product("3", price, product_title="Cargador Baseus GaN 65W rapido")]
        ax.run(creds, tmp_path, ch, day, 8, post=poster(batch), sleep=lambda s: None)
    data = json.loads((tmp_path / ax.PICKS_FILE).read_text())
    assert sorted(c["id"] for c in data["candidates"]) == ["1", "3"]
    assert {c["id"]: c["from_europe"] for c in data["candidates"]} == {"1": True, "3": None}
    assert data["stats"]["no envia desde Europa"] == 1
    assert data["origin_known"] == 2 and data["from_europe"] == 1


def test_run_repeats_an_outdated_probe_once_even_if_the_day_is_already_collected(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    calls = []
    post = poster([product("1", 10.0)], calls=calls)
    ax.run(creds, tmp_path, ch, TODAY, 7, post=post, sleep=lambda s: None)
    probe_path = tmp_path / ax.PROBE_FILE
    assert json.loads(probe_path.read_text())["version"] == ax.PROBE_VERSION
    old = json.loads(probe_path.read_text())
    old["version"] = 1
    probe_path.write_text(json.dumps(old))
    n = len(calls)
    before = (tmp_path / ax.HIST_FILE).read_text()
    assert "sondeo actualizado" in ax.run(creds, tmp_path, ch, TODAY, 8, post=post, sleep=lambda s: None)
    assert len(calls) > n and json.loads(probe_path.read_text())["version"] == ax.PROBE_VERSION
    assert (tmp_path / ax.HIST_FILE).read_text() == before            # el historial no se toca
    assert json.loads((tmp_path / ax.STATUS_FILE).read_text())["consultas"]
    n = len(calls)
    assert "ya recogidos" in ax.run(creds, tmp_path, ch, TODAY, 9, post=post, sleep=lambda s: None)
    assert len(calls) == n


def test_empty_results_are_not_errors_and_per_query_counts_are_recorded():
    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        if merged.get("keywords") == "sin resultados":
            return FakeResp({"aliexpress_affiliate_hotproduct_query_response": {"resp_result": {
                "resp_code": 405, "resp_msg": "The result is empty"}}})
        return FakeResp(ok(merged["method"], [product("1", 10.0, ship_to_days="3", ship_from_country="ES")]))
    items, stats = ax.gather(KEY, SECRET, TRACK, ["sin resultados", "con resultados"], post=post, sleep=lambda s: None)
    assert stats["errores"] == 0 and stats["vacias"] == 1 and stats["llamadas"] == ax.GLOBAL_PAGES + 3
    assert stats["consultas"]["sin resultados"] == 0 and stats["consultas"]["con resultados"] == 1
    assert stats["consultas"]["sin"] == 1                      # la frase vacia se reintenta con su primera palabra
    assert "ship_from_country" in stats["campos"] and "ship_to_days" in stats["campos"]
    assert stats["muestra_productos"][0]["product_id"] == "1" and "promotion_link" not in stats["muestra_productos"][0]
    assert items["1"]["from_europe"] is True


def test_many_empty_queries_in_a_row_do_not_abort_the_day():
    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        if merged.get("keywords") != "buena":
            return FakeResp({"x_response": {"resp_result": {"resp_code": 405, "resp_msg": "empty"}}})
        return FakeResp(ok(merged["method"], [product("1", 10.0)]))
    items, stats = ax.gather(KEY, SECRET, TRACK, ["a", "b", "c", "d", "e", "buena"], post=post, sleep=lambda s: None)
    assert items and stats["errores"] == 0 and stats["vacias"] == 5 and stats["llamadas"] == ax.GLOBAL_PAGES + 6


def test_run_records_the_status_file_and_probes_with_a_working_keyword(tmp_path):
    ch = tmp_path / "ch.json"
    ch.write_text(json.dumps({"categories": [{"url": "/s?k=vacia"}, {"url": "/s?k=buena"}]}))
    seen = []

    def post(url, params=None, data=None, timeout=None):
        merged = {**(params or {}), **(data or {})}
        seen.append(merged.get("keywords"))
        if merged.get("keywords") == "vacia":
            return FakeResp({"x_response": {"resp_result": {"resp_code": 405, "resp_msg": "empty"}}})
        return FakeResp(ok(merged["method"], [product("1", 10.0)]))
    ax.run((KEY, SECRET, TRACK), tmp_path, ch, TODAY, 8, post=post, sleep=lambda s: None)
    status = json.loads((tmp_path / ax.STATUS_FILE).read_text())
    assert status["consultas"]["vacia"] == 0 and status["consultas"]["buena"] == 1 and status["campos"]
    probe_params = json.loads((tmp_path / ax.PROBE_FILE).read_text())["variants"]["busqueda_actual"]["params"]
    assert probe_params["keywords"] == "buena"


def test_repeated_query_adds_only_products_not_yet_in_todays_history(tmp_path):
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    ax.run(creds, tmp_path, ch, TODAY, 7, post=poster([product("1", 10.0)]), sleep=lambda s: None)
    probe_path = tmp_path / ax.PROBE_FILE
    old = json.loads(probe_path.read_text())
    old["version"] = 1
    probe_path.write_text(json.dumps(old))
    batch = [product("1", 99.0), product("2", 20.0, product_title="Otro producto distinto")]
    ax.run(creds, tmp_path, ch, TODAY, 8, post=poster(batch), sleep=lambda s: None)
    hist = feed.load_history(tmp_path / ax.HIST_FILE)
    assert hist["p"]["1"][1:] == [feed.day_no(TODAY), 10.0]          # el ya anotado no se toca
    assert hist["p"]["2"][1:] == [feed.day_no(TODAY), 20.0] and hist["n"] == 2


def test_item_keeps_the_shop_for_the_review_list():
    item = ax.item_from(product("77", 12.5, shop_id=1103573332, shop_name=" Stone's Store "))
    assert item["shop_id"] == "1103573332" and item["shop"] == "Stone's Store"
    assert ax.item_from(product("78", 12.5))["shop_id"] == ""


def test_report_waits_for_six_days_of_history(tmp_path):
    assert ax.MIN_TRACK_DAYS == 6
    ch = channel_file(tmp_path)
    creds = (KEY, SECRET, TRACK)
    for n, price in enumerate([20.0, 20.0, 20.0, 20.0, 14.0]):         # 5 dias: aun pronto
        ax.run(creds, tmp_path, ch, date(2026, 11, 9 + n), 8, post=poster([product("1", price)]), sleep=lambda s: None)
    data = json.loads((tmp_path / ax.PICKS_FILE).read_text())
    assert data["candidates"] == [] and data["stats"]["historial corto"] == 1
    ax.run(creds, tmp_path, ch, date(2026, 11, 14), 8, post=poster([product("1", 14.0)]), sleep=lambda s: None)
    data = json.loads((tmp_path / ax.PICKS_FILE).read_text())
    assert [c["id"] for c in data["candidates"]] == ["1"]               # al sexto dia ya cuenta


def test_keywords_come_from_categories_with_several_searches(tmp_path):
    ch = tmp_path / "ch.json"
    ch.write_text(json.dumps({"categories": [
        {"nombre": "Auriculares", "busquedas": ["auriculares bluetooth", "auriculares diadema"]},
        {"nombre": "Tablets", "query": "tablet android"}, {"nombre": "Lego", "url": "/s?k=lego"},
        {"nombre": "Vacia", "busquedas": []}, "no es una categoria"]}))
    assert ax.keywords_from_channel(ch) == ["auriculares bluetooth", "tablet android", "lego"]


def test_legacy_keywords_are_kept_first_and_covered_families_are_not_repeated(tmp_path):
    ch = tmp_path / "ch.json"
    ch.write_text(json.dumps({"categories": [
        {"nombre": "Auriculares", "busquedas": ["auriculares bluetooth"]},     # ya cubierta por una de siempre
        {"nombre": "Proyectores", "busquedas": ["proyector", "proyector 4k"]},
        {"nombre": "Proyectores 2", "busquedas": ["proyector portatil"]},      # misma familia que la anterior
        {"nombre": "Redes", "busquedas": ["router wifi"]}]}))
    legacy = ("auriculares bluetooth inalambricos", "portatil")
    assert ax.keywords_from_channel(ch, legacy) == ["auriculares bluetooth inalambricos", "portatil", "proyector",
                                                    "router wifi"]
    assert ax.keywords_from_channel(tmp_path / "no.json", legacy) == list(legacy)


def test_real_channel_file_gives_a_usable_list_within_the_call_limit():
    from pathlib import Path
    words = ax.keywords_from_channel(Path(__file__).resolve().parent.parent / "channels" / "concriterio.json",
                                     ax.LEGACY_KEYWORDS)
    assert words[:len(ax.LEGACY_KEYWORDS)] == list(ax.LEGACY_KEYWORDS) and len(ax.LEGACY_KEYWORDS) == 40
    assert len(words) == len(set(words)) and 40 < len(words) < ax.MAX_CALLS - 15   # deja margen a los reintentos


def test_run_collects_with_the_legacy_words_when_the_channel_has_no_k_urls(tmp_path):
    ch = tmp_path / "ch.json"
    ch.write_text(json.dumps({"categories": [{"nombre": "Moviles", "busquedas": ["smartphone libre"]}]}))
    calls = []
    text = ax.run((KEY, SECRET, TRACK), tmp_path, ch, TODAY, 8, post=poster([product("1", 10.0)], calls=calls),
                  sleep=lambda s: None, legacy=("tablet", "portatil"))
    assert [c.get("keywords") for c in calls][:3] == ["tablet", "portatil", "smartphone libre"] and "1 productos" in text


# ---------------------------------------------------------------- enlace corto

def link_response(*links):
    return {"aliexpress_affiliate_link_generate_response": {"resp_result": {"resp_code": 200, "result": {
        "promotion_links": {"promotion_link": [{"promotion_link": x, "source_value": "s"} for x in links]}}}}}


def test_short_link_is_taken_from_the_nested_response_and_sent_with_the_product_page():
    seen = {}

    def post(url, params, data, timeout):
        seen.update(data)
        return FakeResp(link_response("https://s.click.aliexpress.com/e/_DlongerOne123", "https://s.click.aliexpress.com/e/_Dab"))

    link, why = ax.short_link("1005", "k", "s", "trk", post=post, now=lambda: 0)
    assert link == "https://s.click.aliexpress.com/e/_Dab" and why == ""
    assert seen["source_values"] == "https://es.aliexpress.com/item/1005.html" and seen["tracking_id"] == "trk"
    assert seen["promotion_link_type"] == "0"


@pytest.mark.parametrize("resp,msg", [
    (link_response("https://s.click.aliexpress.com/s/" + "x" * 300), "tambien es largo"),
    (link_response(), "no trae enlace"),
    (link_response("https://otra.web/e/x"), "no trae enlace"),
    ({"error_response": {"code": "InsufficientPermission", "msg": "no"}}, "no lo genera"),
])
def test_short_link_falls_back_when_the_api_gives_nothing_usable(resp, msg):
    link, why = ax.short_link("1005", "k", "s", "t", post=lambda *a, **k: FakeResp(resp), now=lambda: 0)
    assert link is None and msg in why


def test_categories_marked_out_of_aliexpress_are_not_searched(tmp_path):
    import json
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"categories": [
        {"nombre": "A", "emoji": "a", "busquedas": ["drone con camara"]},
        {"nombre": "B", "emoji": "b", "aliexpress": False, "busquedas": ["aceite de oliva"]},
    ]}), encoding="utf-8")
    words = ax.keywords_from_channel(f)
    assert "aceite de oliva" not in words and len(words) == 1
