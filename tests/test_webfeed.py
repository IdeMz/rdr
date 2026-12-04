import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import deals
import webfeed

NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)


def amz(hours_ago, **kw):
    return {"t": (NOW - timedelta(hours=hours_ago)).isoformat(), "title": "Auriculares X", "p": 49.99, "d": 30,
            "c": "Auriculares", "e": "🎧", "m": 900, "v": [], **kw}


def test_amazon_goes_without_tag_and_with_telegram_link():
    it = webfeed.item_from_posted("B0TEST0001", amz(1, op=71.4, img="https://m.media-amazon.com/i.jpg"), "canal")
    assert it["url"] == "https://www.amazon.es/dp/B0TEST0001" and "tag=" not in it["url"]
    assert it["tienda"] == "amazon" and it["asin"] == "B0TEST0001"
    assert (it["precio"], it["precio_antes"], it["descuento"]) == (49.99, 71.4, 30)
    assert it["telegram"] == "https://t.me/canal/900" and it["imagen"].endswith("i.jpg")


def test_store_offers_keep_their_affiliate_link():
    e = amz(1, u="https://www.awin1.com/pclick.php?p=1&a=2&m=3", st="POWERPLANET")
    it = webfeed.item_from_posted("pp:1", e)
    assert it["tienda"] == "powerplanet" and it["url"] == e["u"] and "asin" not in it and "telegram" not in it


def test_bad_entries_are_skipped():
    assert webfeed.item_from_posted("B0TEST0001", {"title": "x"}) is None          # sin fecha
    assert webfeed.item_from_posted("ae:1", amz(1)) is None                         # tienda sin enlace
    assert webfeed.item_from_posted("B0TEST0001", amz(1, title="")) is None


def test_feed_keeps_old_offers_beyond_the_state_and_drops_them_after_the_days(tmp_path):
    path = tmp_path / webfeed.FILE
    assert webfeed.update(path, {"B0OLD00001": amz(24 * 10)}, NOW, 30)
    # el estado del canal ya no la tiene, pero la web la conserva hasta los 30 dias
    assert webfeed.update(path, {"B0NEW00001": amz(1)}, NOW, 30)
    data = json.loads(path.read_text())
    assert [o["id"] for o in data["ofertas"]] == ["B0NEW00001", "B0OLD00001"] and data["total"] == 2
    webfeed.update(path, {}, NOW + timedelta(days=21), 30)
    assert [o["id"] for o in json.loads(path.read_text())["ofertas"]] == ["B0NEW00001"]


def test_feed_is_not_rewritten_when_nothing_changes(tmp_path):
    path = tmp_path / webfeed.FILE
    posted = {"B0TEST0001": amz(1)}
    assert webfeed.update(path, posted, NOW, 30)
    before = path.read_text()
    assert not webfeed.update(path, posted, NOW + timedelta(minutes=5), 30)
    assert path.read_text() == before  # ni siquiera cambia "actualizado": no hay commit


def test_repost_after_a_price_drop_moves_the_offer_up(tmp_path):
    path = tmp_path / webfeed.FILE
    webfeed.update(path, {"A": amz(48), "B0TEST0001": amz(30)}, NOW, 30)
    webfeed.update(path, {"B0TEST0001": amz(0, p=39.99, pa=49.99)}, NOW, 30)
    first = json.loads(path.read_text())["ofertas"][0]
    assert first["id"] == "B0TEST0001" and first["precio"] == 39.99 and first["bajada_desde"] == 49.99


def test_file_is_valid_json_with_one_offer_per_line(tmp_path):
    path = tmp_path / webfeed.FILE
    webfeed.update(path, {f"B0TEST000{i}": amz(i) for i in range(3)}, NOW, 30)
    text = path.read_text()
    assert json.loads(text)["total"] == 3 and len(text.splitlines()) == 5  # cabecera, 3 ofertas y cierre


def test_update_web_feed_reads_the_channel_state_and_never_breaks(tmp_path, monkeypatch):
    ch = deals.Channel(name="t", token_env="T", chat_env="C", queries=["x"], web_feed_days=30, web_telegram="canal")
    (tmp_path / "t.json").write_text(json.dumps({"posted": {"B0TEST0001": amz(1)}}))
    assert deals.update_web_feed(ch, NOW, tmp_path)
    assert json.loads((tmp_path / webfeed.FILE).read_text())["ofertas"][0]["telegram"] == "https://t.me/canal/900"
    monkeypatch.setattr(webfeed, "update", lambda *a: 1 / 0)
    assert deals.update_web_feed(ch, NOW, tmp_path) is False


def test_publications_store_old_price_and_image_for_the_web():
    p = deals.Product(asin="B0TEST0001", title="x", price=10.0, old_price=20.0, image="https://img/a.jpg")
    assert deals._web_extra(p) == {"op": 20.0, "img": "https://img/a.jpg"}
    assert deals._web_extra(deals.Product(asin="B0TEST0001", title="x", price=10.0)) == {}


def test_concriterio_config_has_the_web_feed():
    ch = deals.load_channel(Path(__file__).resolve().parent.parent / "channels" / "concriterio.json")
    assert ch.web_feed_days == 30 and ch.web_telegram


TG_HTML = """
<div class="tgme_widget_message" data-post="canal/{a}"><a class="tgme_widget_message_photo_wrap" style="width:800px;background-image:url('https://cdn4.telesco.pe/file/{a}.jpg')"></a></div>
<div class="tgme_widget_message" data-post="canal/{b}"><div class="tgme_widget_message_text">sin foto</div></div>
<div class="tgme_widget_message" data-post="otro/{b}"><a class="tgme_widget_message_photo_wrap" style="background-image:url('https://x/y.jpg')"></a></div>
"""


class Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


def test_tg_photos_reads_the_photo_of_each_message():
    assert webfeed.tg_photos(TG_HTML.format(a=10, b=11), "canal") == {10: "https://cdn4.telesco.pe/file/10.jpg"}


def test_backfill_walks_back_through_the_public_pages(tmp_path):
    path = tmp_path / webfeed.FILE
    posted = {f"B0TEST00{n:02d}": amz(n, m=n) for n in (5, 30, 40)}
    posted["B0TEST0099"] = amz(0, m=99, img="https://amazon/foto.jpg")  # ya tiene foto: no se toca
    webfeed.update(path, posted, NOW, 30, "canal")
    pages = {41: TG_HTML.format(a=40, b=30), 30: TG_HTML.format(a=5, b=20)}
    calls = []

    def get(url, params, **kw):
        calls.append(params["before"])
        return Resp(pages.get(params["before"], ""))

    assert webfeed.backfill_from_telegram(path, "canal", get=get, pause=lambda s: None) == 2
    assert calls == [41, 30]  # hasta llegar al mensaje mas antiguo que faltaba
    fotos = {o["id"]: o.get("imagen") for o in json.loads(path.read_text())["ofertas"]}
    assert fotos == {"B0TEST0099": "https://amazon/foto.jpg", "B0TEST0040": "https://cdn4.telesco.pe/file/40.jpg",
                     "B0TEST0030": None, "B0TEST0005": "https://cdn4.telesco.pe/file/5.jpg"}
    # y la siguiente actualizacion normal conserva las fotos recuperadas
    assert not webfeed.update(path, posted, NOW + timedelta(minutes=5), 30, "canal")


def test_backfill_runs_once_and_gives_up_after_three_failures(tmp_path, monkeypatch):
    ch = deals.Channel(name="t", token_env="T", chat_env="C", queries=["x"], web_feed_days=30, web_telegram="canal")
    (tmp_path / "t.json").write_text(json.dumps({"posted": {"B0TEST0001": amz(1)}}))
    n = []
    monkeypatch.setattr(webfeed, "backfill_from_telegram", lambda *a: n.append(1) or 1 / 0)
    for _ in range(5):
        deals.update_web_feed(ch, NOW, tmp_path)
    assert len(n) == 3
    (tmp_path / "t.json").write_text(json.dumps({"posted": {"B0TEST0001": amz(1)}}))
    monkeypatch.setattr(webfeed, "backfill_from_telegram", lambda *a: n.append(1) or 7)
    for _ in range(3):
        deals.update_web_feed(ch, NOW, tmp_path)
    assert len(n) == 4 and json.loads((tmp_path / "t.json").read_text())["web_fotos_tg"] == {"hecho": True, "fotos": 7}
