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
