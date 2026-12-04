"""Fichero de ofertas para la web (state/ofertas_web.json).

Recoge las ofertas publicadas en el canal de los ultimos `dias` dias, con lo que la web necesita para pintarlas,
buscarlas y filtrarlas. Se reescribe solo cuando cambia algo (para no llenar el historial de git) y la web lo lee de
https://raw.githubusercontent.com/IdeMz/rdr/main/state/ofertas_web.json

Amazon va SIN etiqueta de afiliado: la web pone la suya. PowerPlanet y AliExpress llevan su enlace de afiliado tal cual
(no se pueden reetiquetar).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

FILE = "ofertas_web.json"
VERSION = 1
STORES = {"POWERPLANET": "powerplanet", "ALIEXPRESS": "aliexpress"}


def _ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def item_from_posted(key: str, e: dict, tg_user: str = "") -> dict | None:
    """Una publicacion del estado del canal -> oferta para la web (None si le falta lo minimo)."""
    when = _ts(e.get("t"))
    title = (e.get("title") or "").strip()
    if when is None or not title:
        return None
    store = STORES.get((e.get("st") or "").upper(), "amazon")
    if store == "amazon":
        if not key or ":" in key:
            return None
        url = f"https://www.amazon.es/dp/{key}"
    else:
        url = e.get("u") or ""
        if not url:
            return None
    item = {
        "id": key,
        "tienda": store,
        "titulo": title,
        "url": url,
        "fecha": when.isoformat(timespec="seconds"),
        "categoria": e.get("c") or "",
        "emoji": e.get("e") or "",
    }
    if store == "amazon":
        item["asin"] = key
    if isinstance(e.get("p"), (int, float)) and e["p"] > 0:
        item["precio"] = round(float(e["p"]), 2)
    if isinstance(e.get("op"), (int, float)) and e["op"] and item.get("precio") and e["op"] > item["precio"]:
        item["precio_antes"] = round(float(e["op"]), 2)
    if isinstance(e.get("d"), int) and e["d"] > 0:
        item["descuento"] = e["d"]
    if isinstance(e.get("pa"), (int, float)) and e["pa"]:
        item["bajada_desde"] = round(float(e["pa"]), 2)  # se repitio porque bajo desde este precio
    if e.get("img"):
        item["imagen"] = e["img"]
    if tg_user and isinstance(e.get("m"), int):
        item["telegram"] = f"https://t.me/{tg_user}/{e['m']}"
    return item


def build(old: dict, posted: dict, now: datetime, days: int, tg_user: str = "") -> dict:
    """Junta lo que ya habia con lo publicado, quita lo que tiene mas de `days` dias y ordena (lo mas nuevo primero)."""
    limit = now - timedelta(days=days)
    items = {}
    for it in old.get("ofertas", []) if isinstance(old.get("ofertas"), list) else []:
        if isinstance(it, dict) and it.get("id"):
            items[it["id"]] = it
    for key, e in posted.items():
        if not isinstance(e, dict):
            continue
        it = item_from_posted(key, e, tg_user)
        if it is None:
            continue
        prev = items.get(key)
        if prev is None or prev.get("fecha", "") <= it["fecha"]:
            if prev and not it.get("imagen") and prev.get("imagen") and prev.get("fecha") == it["fecha"]:
                it["imagen"] = prev["imagen"]
            items[key] = it
    keep = [it for it in items.values() if (_ts(it.get("fecha")) or limit) > limit]
    keep.sort(key=lambda it: it["fecha"], reverse=True)
    return {"version": VERSION, "dias": days, "ofertas": keep}


def update(path: Path, posted: dict, now: datetime, days: int, tg_user: str = "") -> bool:
    """Actualiza el fichero de la web; True si ha cambiado. 'actualizado' solo cambia cuando cambian las ofertas."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(old, dict):
            old = {}
    except (OSError, ValueError):
        old = {}
    new = build(old, posted, now, days, tg_user)
    if old.get("ofertas") == new["ofertas"] and old.get("dias") == days and old.get("version") == VERSION:
        return False
    head = {"version": VERSION, "actualizado": now.isoformat(timespec="seconds"), "dias": days,
            "total": len(new["ofertas"])}
    # Una oferta por linea: JSON valido, ligero y con cambios faciles de ver en GitHub.
    lines = ",\n".join(json.dumps(it, ensure_ascii=False, separators=(",", ":")) for it in new["ofertas"])
    text = json.dumps(head, ensure_ascii=False, separators=(",", ":"))[:-1] + ',"ofertas":[\n' + lines + "\n]}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return True
