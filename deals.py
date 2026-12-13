#!/usr/bin/env python3
"""Publica ofertas de Amazon.es en canales de Telegram.

Cada canal es un JSON en channels/. El estado anti-repeticion vive en state/.

    python deals.py --all
    python deals.py --channel NOMBRE [--dry-run]
    python deals.py --channel NOMBRE --html pagina.html     # prueba sin red
    python deals.py --all --force                            # ignora horario e intervalo
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import random
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, timedelta, timezone
from html import escape, unescape
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus, urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps

import feed
import aliexpress
import review
import crossamz
import webfeed
import manual
import pricehist
import storeposts

ROOT = Path(__file__).resolve().parent
BASE = "https://www.amazon.es"
REVIEW_CHANNEL = "concriterio"  # canal cuyo chat privado recibe la lista de revision
TELEGRAM_API = "https://api.telegram.org"
PHOTO_SIZE = 1200  # lado del cuadrado: con fotos siempre cuadradas, todos los posts miden igual de ancho
PHOTO_MARGIN = 40  # aire alrededor del producto, en pixeles
MAX_IMAGE_BYTES = 12 * 1024 * 1024
IMAGE_HOST_SUFFIXES = (".media-amazon.com", ".ssl-images-amazon.com",  # y las de PowerPlanet/AliExpress (a mano)
                       ".powerplanetonline.com", ".aliexpress-media.com", ".alicdn.com", ".productserve.com")

_ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"

# Perfiles completos de navegador: cada uno lleva las cabeceras coherentes entre si (un Chrome con
# cabeceras de Firefox delata al bot). Se evita 'br' en Accept-Encoding: requests no lo descomprime
# sin librerias extra. Solo perfiles de escritorio: la version movil de Amazon tiene otro HTML.
HEADER_PROFILES = [
    {  # Chrome en Windows
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36",
        "Accept": _ACCEPT_HTML,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "sec-ch-ua": '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    {  # Edge en Windows
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0",
        "Accept": _ACCEPT_HTML,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "sec-ch-ua": '"Microsoft Edge";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    {  # Chrome en Mac
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36",
        "Accept": _ACCEPT_HTML,
        "Accept-Language": "es-ES,es;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate",
        "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    {  # Firefox en Windows
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.8,en-US;q=0.5,en;q=0.3",
        "Accept-Encoding": "gzip, deflate",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
        "DNT": "1",
    },
    {  # Firefox en Linux
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.5",
        "Accept-Encoding": "gzip, deflate",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    {  # Safari en Mac
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Safari/605.1.15",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
    },
]

BLOCK_MARKERS = (
    "Introduce los caracteres que ves",
    "validateCaptcha",
    "api-services-support@amazon",
    "Enter the characters you see",
    "To discuss automated access",
)

log = logging.getLogger("deals")
sleep = time.sleep  # sustituible en tests


# --------------------------------------------------------------------------
# Secretos: nunca deben acabar en logs ni en mensajes de error
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")
_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    if value and len(value) >= 6:
        _secrets.add(value)


def scrub(text: str) -> str:
    """Tapa cualquier token de Telegram y cualquier secreto registrado."""
    text = TOKEN_RE.sub("***", text)
    for secret in _secrets:
        text = text.replace(secret, "***")
    return text


class _ScrubFormatter(logging.Formatter):
    """Tapa secretos en el texto final, incluidas excepciones, sin tocar el registro original."""

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_ScrubFormatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for noisy in ("urllib3", "requests", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_secret(name: str) -> str | None:
    """Lee un secreto del entorno o del JSON ALL_SECRETS (workflow de Actions)."""
    value = os.environ.get(name)
    if not value:
        raw = os.environ.get("ALL_SECRETS")
        if raw:
            try:
                data = json.loads(raw)
            except ValueError:
                data = None
            if isinstance(data, dict):
                value = data.get(name)
    if value:
        register_secret(value)
    return value or None


def load_dotenv(path: Path | None = None) -> None:
    """Carga un .env local (solo para pruebas en tu ordenador)."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# --------------------------------------------------------------------------
# Configuracion de canal
# --------------------------------------------------------------------------


class ConfigError(Exception):
    pass


X_STRIKE_MARK = "\u0336"  # trazo combinado "largo"; otras opciones: U+0335 (corto), U+0338 y U+0337 (barras)


@dataclass
class Channel:
    name: str
    token_env: str
    chat_env: str
    queries: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    pages: int = 1
    search_params: str = ""
    min_discount: int = 20
    max_discount: int = 0  # 0 = sin tope; util contra precios recomendados inflados
    min_listing_days: int = 60  # dias minimos desde el alta del producto en Amazon.es (0 = no comprobar)
    min_history_drop: int = 10  # % minimo por debajo del precio mas alto reciente de la ficha (0 = no comprobar)
    # Precio de referencia real de la ficha ("El precio mas bajo de los ultimos 30 dias" / "Precio mediano"):
    # "off" no mira, "soft" rechaza si el precio actual esta por encima de esa referencia y acepta si la ficha
    # no la trae, "strict" ademas rechaza lo que no la trae.
    price_check: str = "off"
    price_tolerance: int = 3  # % que el precio actual puede superar la referencia sin rechazarse
    # Historial propio: el bot anota los precios que ve en los listados y, con unos dias de datos, lo usa
    # como referencia cuando la ficha no trae la suya. Solo actua si price_check no es "off".
    own_history: bool = True
    # Ademas de cada busqueda, mira la misma dentro del departamento "Ofertas" de Amazon (&i=todays-deals).
    # Si esa pagina falla o viene vacia se sigue con la busqueda normal.
    deals_search: bool = False
    min_price: float = 0
    max_price: float = 0  # 0 = sin tope
    min_rating: float = 4.0
    min_reviews: int = 50
    max_posts: int = 1
    repeat_days: int = 14
    # Un producto ya publicado puede volver a salir antes de 'repeat_days' si ahora es al menos un
    # 'repost_drop' % mas barato que la ultima vez y han pasado 'repost_min_days' dias (0 = nunca)
    repost_drop: int = 10
    repost_min_days: int = 3
    similarity: float = 0.5
    # No sale otro producto "del mismo tipo" (p. ej. otro protector de pantalla, de otro modelo) hasta que pasen
    # estas horas desde el ultimo publicado (0 = sin esta regla)
    same_kind_hours: int = 12
    skip_sponsored: bool = True
    footer: str = ""
    # Pie del mensaje: tienda, boton de la web propia y boton de voto
    store: str = "AMAZON"  # nombre de la tienda que sale en el mensaje y en el boton de compra
    website_url: str = ""  # boton con tu web (https://...); vacio = sin boton
    website_label: str = ""  # texto del boton; si va vacio se usa la direccion sin https://
    vote_button: bool = False  # boton 👍 con contador (se actualiza en la siguiente ejecucion)
    enabled: bool = True
    # Categorias en rotacion: cada publicacion mira primero la que lleva mas tiempo sin visitarse.
    # Cada una: {"nombre", "url" o "query", y opcionalmente min_discount, max_discount, min_price,
    # max_price, min_rating, min_reviews, pages, search_params}. "emoji" se admite y se ignora.
    categories: list = field(default_factory=list)
    searches_per_run: int = 3  # categorias que se prueban como maximo en una ejecucion
    # Ubicacion de entrega: sin ella Amazon enseña precios sin IVA a los servidores de fuera de España
    postal_code: str = "28001"
    require_spain: bool = True
    # Horario y ritmo de publicacion
    timezone: str = "Europe/Madrid"
    window_start: str = "08:00"
    window_end: str = "23:00"
    interval_min: int = 30
    interval_max: int = 35
    retry_minutes: int = 10  # espera tras un intento sin candidatos o con bloqueo
    # Resumen diario en el canal: hora local (HH:MM) a partir de la cual se envia; vacio = sin resumen
    summary_time: str = ""
    # Avisos privados por Telegram cuando algo falla varias veces seguidas
    alert_chat_env: str = "TG_ALERT_CHAT"  # secreto con tu ID de chat (si no existe, no se avisa)
    alert_after: int = 3  # fallos seguidos (bloqueo, ubicacion, Telegram, error) antes de avisar
    alert_after_empty: int = 6  # intentos seguidos sin ningun producto que publicar
    alert_repeat_min: int = 180  # minutos entre avisos mientras siga el problema
    # Oferta de reserva: si Amazon falla, el bot te envia por privado un producto ya preparado con un
    # boton para publicarlo en el canal (o descartarlo). Necesita el chat privado de avisos.
    manual_offer: bool = True
    manual_after: int = 2  # fallos seguidos antes de ofrecerte una oferta de reserva
    manual_repeat_min: int = 60  # minutos hasta ofrecerte otra si no has contestado
    reserve_size: int = 3  # ofertas buenas que se guardan de reserva en cada publicacion
    reserve_hours: int = 3  # horas que vale una oferta de reserva (despues el precio puede haber cambiado)
    # Texto listo para X: el bot te lo manda por privado (foto + texto en bloque, para copiar y pegar)
    x_copy: bool = False
    x_min_discount: int = 30  # solo ofertas con al menos este descuento (en %)
    x_max_per_day: int = 6  # como mucho tantos textos al dia
    x_button: bool = True  # boton que abre X con el texto ya escrito (solo si x_copy esta activo)
    wa_button: bool = True  # boton que abre WhatsApp con el mismo texto ya escrito (eliges tu el chat o canal)
    x_hashtags: str = ""  # por ejemplo "#chollo #amazon"; vacio = sin etiquetas
    x_disclosure: str = ""  # por ejemplo "Enlace afiliado"; vacio = sin aviso
    x_strike_mark: str = X_STRIKE_MARK  # signo que tacha el PVPR en el texto para X (se puede cambiar sin tocar codigo)
    x_strike: bool = True  # false = el PVPR sale sin tachar (solo con el ❌ delante)
    x_euro_space: bool = False  # true = "12,50 €" en vez de "12,50€" (en X para ordenador el trazo se escapa al €)
    # Resumen del dia para WhatsApp: tras publicar el resumen en el canal, te manda por privado la misma lista en
    # formato de WhatsApp (*negrita*, enlaces a la vista) dentro de un bloque con boton de copiar.
    whatsapp_summary: bool = False
    # Ofertas de PowerPlanet y AliExpress entre las de Amazon: a partir de `store_start` (AAAA-MM-DD; vacio = apagado)
    # salen `store_daily` al dia de cada tienda, sin horas fijas, con #publicidad y el enlace de afiliado intacto.
    store_start: str = ""
    store_daily: dict = field(default_factory=dict)  # {"powerplanet": 2, "aliexpress": 2}
    store_max_delivery_days: int = 5  # PowerPlanet: si la ficha promete la entrega mas tarde, no se publica
    # Caducidades a recordar por privado: {"Token de GitHub (PAT)": "2027-12-04"}. Avisa a 14, 7, 3, 2 y 1 dias,
    # el dia que caduca y cada dia despues hasta que cambies la fecha.
    renewals: dict = field(default_factory=dict)
    # Fichero para la web (state/ofertas_web.json) con las ofertas de los ultimos N dias; 0 = no se genera.
    web_feed_days: int = 0
    web_telegram: str = ""  # usuario publico del canal (t.me/<usuario>/<mensaje>) para enlazar cada publicacion
    # Al pulsar "Publicar" en una vista previa, la oferta entra en una cola y sale en el siguiente hueco del ritmo
    # normal (no al momento). false = se publica nada mas pulsar.
    manual_queue: bool = False
    manual_queue_hours: int = 8  # una oferta en cola mas vieja que esto caduca (el precio ya habra cambiado)


def load_channel(path: Path) -> Channel:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path.name}: no se puede leer ({type(exc).__name__})") from None
    if not isinstance(cfg, dict):
        raise ConfigError(f"{path.name}: debe ser un objeto JSON")
    known = {f.name for f in fields(Channel)}
    unknown = set(cfg) - known
    if unknown:
        raise ConfigError(f"{path.name}: claves desconocidas: {', '.join(sorted(unknown))}")
    missing = [k for k in ("name", "token_env", "chat_env") if not cfg.get(k)]
    if missing:
        raise ConfigError(f"{path.name}: faltan claves: {', '.join(missing)}")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(cfg["name"])):
        raise ConfigError(f"{path.name}: 'name' solo admite letras, numeros, _ y -")
    ch = Channel(**cfg)
    if not ch.queries and not ch.urls and not ch.categories:
        raise ConfigError(f"{path.name}: hace falta 'queries', 'urls' o 'categories'")
    validate_categories(ch, path.name)
    if ch.website_url and not ch.website_url.startswith("https://"):
        raise ConfigError(f"{path.name}: 'website_url' debe empezar por https://")
    if ch.summary_time:
        try:
            hhmm(ch.summary_time)
        except ValueError:
            raise ConfigError(f"{path.name}: 'summary_time' debe ser HH:MM (o vacio)") from None
    if min(ch.alert_after, ch.alert_after_empty, ch.alert_repeat_min) < 1:
        raise ConfigError(f"{path.name}: los valores 'alert_*' deben ser al menos 1")
    if ch.x_min_discount < 0 or ch.x_max_per_day < 0:
        raise ConfigError(f"{path.name}: 'x_min_discount' y 'x_max_per_day' no pueden ser negativos")
    if min(ch.manual_after, ch.manual_repeat_min, ch.reserve_hours) < 1 or ch.reserve_size < 0:
        raise ConfigError(f"{path.name}: valores 'manual_*' / 'reserve_*' no validos")
    if len(ch.x_strike_mark) != 1 or not unicodedata.combining(ch.x_strike_mark):
        raise ConfigError(f"{path.name}: 'x_strike_mark' debe ser un unico signo combinado (por ejemplo U+0336)")
    if ch.store_start:
        try:
            date.fromisoformat(ch.store_start)
        except ValueError:
            raise ConfigError(f"{path.name}: 'store_start' debe ser AAAA-MM-DD (o vacio)") from None
    if (not isinstance(ch.store_daily, dict) or set(ch.store_daily) - set(storeposts.STORES)
            or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in ch.store_daily.values())):
        raise ConfigError(f"{path.name}: 'store_daily' debe ser {{\"powerplanet\": n, \"aliexpress\": n}} con enteros >= 0")
    if ch.manual_queue_hours < 1:
        raise ConfigError(f"{path.name}: 'manual_queue_hours' debe ser al menos 1")
    if ch.store_max_delivery_days < 1:
        raise ConfigError(f"{path.name}: 'store_max_delivery_days' debe ser al menos 1")
    if not isinstance(ch.renewals, dict) or any(not isinstance(k, str) or not k.strip() for k in ch.renewals):
        raise ConfigError(f"{path.name}: 'renewals' debe ser {{\"nombre\": \"AAAA-MM-DD\"}}")
    if not 0 <= ch.web_feed_days <= 90:
        raise ConfigError(f"{path.name}: 'web_feed_days' debe estar entre 0 y 90")
    for name, when in ch.renewals.items():
        try:
            date.fromisoformat(when)
        except (TypeError, ValueError):
            raise ConfigError(f"{path.name}: 'renewals' -> '{name}' debe ser una fecha AAAA-MM-DD") from None
    if ch.same_kind_hours < 0:
        raise ConfigError(f"{path.name}: 'same_kind_hours' no puede ser negativo")
    if not 0 <= ch.repost_drop < 100 or ch.repost_min_days < 1:
        raise ConfigError(f"{path.name}: 'repost_drop' va de 0 a 99 y 'repost_min_days' debe ser al menos 1")
    if ch.searches_per_run < 1:
        raise ConfigError(f"{path.name}: 'searches_per_run' debe ser al menos 1")
    for url in ch.urls:
        if not url.startswith(BASE + "/"):
            raise ConfigError(f"{path.name}: las urls deben empezar por {BASE}/")
    if ch.search_params and not ch.search_params.startswith("&"):
        raise ConfigError(f"{path.name}: 'search_params' debe empezar por &")
    if not re.fullmatch(r"\d{5}", str(ch.postal_code)):
        raise ConfigError(f"{path.name}: 'postal_code' debe tener 5 cifras")
    try:
        ZoneInfo(ch.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"{path.name}: zona horaria desconocida: {ch.timezone}") from None
    try:
        start, end = hhmm(ch.window_start), hhmm(ch.window_end)
    except ValueError:
        raise ConfigError(f"{path.name}: 'window_start' y 'window_end' deben ser HH:MM") from None
    if start >= end:
        raise ConfigError(f"{path.name}: 'window_start' debe ser anterior a 'window_end'")
    if not 0 < ch.interval_min <= ch.interval_max:
        raise ConfigError(f"{path.name}: intervalo no valido (interval_min <= interval_max, mayores que 0)")
    if ch.retry_minutes < 1:
        raise ConfigError(f"{path.name}: 'retry_minutes' debe ser al menos 1")
    if ch.max_discount and ch.max_discount <= ch.min_discount:
        raise ConfigError(f"{path.name}: 'max_discount' debe ser mayor que 'min_discount' (o 0)")
    if not 0 <= ch.min_history_drop <= 90:
        raise ConfigError(f"{path.name}: 'min_history_drop' debe estar entre 0 y 90")
    if ch.min_listing_days < 0:
        raise ConfigError(f"{path.name}: 'min_listing_days' no puede ser negativo")
    if ch.price_check not in ("off", "soft", "strict"):
        raise ConfigError(f"{path.name}: 'price_check' debe ser off, soft o strict")
    if not 0 <= ch.price_tolerance <= 50:
        raise ConfigError(f"{path.name}: 'price_tolerance' debe estar entre 0 y 50")
    if not isinstance(ch.own_history, bool):
        raise ConfigError(f"{path.name}: 'own_history' debe ser true o false")
    if not isinstance(ch.deals_search, bool):
        raise ConfigError(f"{path.name}: 'deals_search' debe ser true o false")
    if not isinstance(ch.x_button, bool):
        raise ConfigError(f"{path.name}: 'x_button' debe ser true o false")
    if not isinstance(ch.wa_button, bool):
        raise ConfigError(f"{path.name}: 'wa_button' debe ser true o false")
    return ch


CATEGORY_OVERRIDES = (
    "min_discount", "max_discount", "min_price", "max_price", "min_rating", "min_reviews", "pages",
    "search_params", "deals_search",
)
CATEGORY_KEYS = {"nombre", "emoji", "url", "query", "busquedas", "aliexpress", *CATEGORY_OVERRIDES}


def category_target(cat: dict) -> dict:
    """Parte de la configuracion del canal que cambia para esta categoria."""
    if cat.get("url"):
        url = cat["url"]
        return {"queries": [], "urls": [url if url.startswith("http") else BASE + url]}
    if cat.get("busquedas"):  # varias busquedas: cada visita usa una al azar, para no ver siempre lo mismo
        return {"queries": [random.choice(cat["busquedas"])], "urls": []}
    return {"queries": [cat["query"]], "urls": []}


def category_channel(ch: Channel, cat: dict) -> Channel:
    """El canal con los ajustes propios de la categoria (descuentos, precios, paginas...)."""
    over = {k: cat[k] for k in CATEGORY_OVERRIDES if k in cat}
    return replace(ch, categories=[], **category_target(cat), **over)


def validate_categories(ch: Channel, fname: str) -> None:
    if not isinstance(ch.categories, list):
        raise ConfigError(f"{fname}: 'categories' debe ser una lista")
    seen = set()
    for cat in ch.categories:
        if not isinstance(cat, dict) or not cat.get("nombre"):
            raise ConfigError(f"{fname}: cada categoria necesita 'nombre'")
        name = cat["nombre"]
        if name in seen:
            raise ConfigError(f"{fname}: categoria repetida: {name}")
        seen.add(name)
        extra = set(cat) - CATEGORY_KEYS
        if extra:
            raise ConfigError(f"{fname}: categoria {name}: claves desconocidas: {', '.join(sorted(extra))}")
        if sum(bool(cat.get(k)) for k in ("url", "query", "busquedas")) != 1:
            raise ConfigError(f"{fname}: categoria {name}: indica 'url', 'query' o 'busquedas' (solo una)")
        if "busquedas" in cat and not (
            isinstance(cat["busquedas"], list) and all(isinstance(q, str) and q.strip() for q in cat["busquedas"])
        ):
            raise ConfigError(f"{fname}: categoria {name}: 'busquedas' debe ser una lista de textos")
        url = cat.get("url")
        if url and not (url.startswith("/") or url.startswith(BASE + "/")):
            raise ConfigError(f"{fname}: categoria {name}: la url debe empezar por / o {BASE}/")
        try:
            cch = category_channel(ch, cat)
        except TypeError:
            raise ConfigError(f"{fname}: categoria {name}: ajustes no validos") from None
        if cch.max_discount and cch.max_discount <= cch.min_discount:
            raise ConfigError(f"{fname}: categoria {name}: 'max_discount' debe ser mayor que 'min_discount'")


def category_order(ch: Channel, visited: dict) -> list[dict]:
    """Orden aleatorio por tramos: primero las nunca visitadas, luego las visitadas hace tiempo
    y al final la mitad mas reciente, para que ninguna se repita pronto."""
    cats = list(ch.categories)
    never = [c for c in cats if c["nombre"] not in visited]
    seen = sorted((c for c in cats if c["nombre"] in visited), key=lambda c: visited[c["nombre"]])
    keep = min(len(seen), len(cats) // 2)  # cuantas se consideran "recientes"
    recent = seen[len(seen) - keep:]
    older = seen[: len(seen) - keep]
    for tier in (never, older, recent):
        random.shuffle(tier)
    return never + older + recent


def hhmm(value: str) -> int:
    """'08:30' -> minutos desde medianoche."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError(value)
    return int(m.group(1)) * 60 + int(m.group(2))


def in_window(now: datetime, ch: Channel) -> bool:
    local = now.astimezone(ZoneInfo(ch.timezone))
    minutes = local.hour * 60 + local.minute
    return hhmm(ch.window_start) <= minutes <= hhmm(ch.window_end)


# --------------------------------------------------------------------------
# Parseo de Amazon
# --------------------------------------------------------------------------


@dataclass
class Product:
    asin: str
    title: str
    price: float | None
    old_price: float | None = None
    rating: float | None = None
    reviews: int | None = None
    image: str | None = None
    sponsored: bool = False
    via: str = ""  # de donde salio: "busqueda", "ofertas" (solo en la busqueda de Ofertas) o "ambas"
    url: str = ""    # enlace de afiliado ya hecho (PowerPlanet, AliExpress); vacio = Amazon con el tag
    store: str = ""  # tienda (POWERPLANET, ALIEXPRESS); vacio = la del canal (Amazon)
    before: float | None = None  # precio de la vez anterior, si se repite porque ha bajado

    @property
    def discount(self) -> int:
        if self.price and self.old_price and self.old_price > self.price:
            return round((1 - self.price / self.old_price) * 100)
        return 0


def parse_price(text: str | None) -> float | None:
    """'1.299,99 €' -> 1299.99"""
    if not text:
        return None
    cleaned = re.sub(r"[^\d.,]", "", text)
    if not cleaned:
        return None
    cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_rating(text: str | None) -> float | None:
    """'4,5 de 5 estrellas' -> 4.5"""
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:de|/)\s*5", text)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


def parse_count(text: str | None) -> int | None:
    """'1.234' -> 1234 ; '(2,5 mil)' -> 2500"""
    if not text:
        return None
    m = re.search(r"(\d[\d.,]*)\s*(mil|k|m)?\b", text, re.I)
    if not m:
        return None
    number, suffix = m.group(1), (m.group(2) or "").lower()
    if suffix in ("mil", "k", "m"):
        try:
            value = float(number.replace(".", "").replace(",", "."))
        except ValueError:
            return None
        return int(round(value * (1_000_000 if suffix == "m" else 1000)))
    digits = re.sub(r"[.,]", "", number)
    return int(digits) if digits else None


def _text(el) -> str:
    if el is None:
        return ""
    return el.get_text(" ", strip=True) or el.get("aria-label", "") or ""


def _is_unit_price(span) -> bool:
    """True si ese precio es el de por kilo / litro / unidad, como '(33,98 €/kg)'.

    Amazon lo pinta con las mismas clases que el precio tachado, pero va entre parentesis y seguido de '/kg'.
    """
    after = "".join(sib.get_text() if hasattr(sib, "get_text") else str(sib) for sib in span.next_siblings)
    before = "".join(
        sib.get_text() if hasattr(sib, "get_text") else str(sib) for sib in span.previous_siblings
    )
    if re.match(r"\s*\)?\s*/\s*[A-Za-zµ0-9]", after):
        return True
    return bool(re.search(r"\(\s*$", before)) and "/" in after[:12]


def parse_old_price(card) -> float | None:
    """Precio anterior (PVPR / tachado) de una tarjeta, sin confundirlo con el precio por kilo o litro."""
    spans = [s for s in card.select("span.a-price.a-text-price") if not _is_unit_price(s)]
    if not spans:
        return None
    struck = [s for s in spans if s.get("data-a-strike") == "true"]
    for span in struck or spans:
        value = parse_price(_text(span.select_one("span.a-offscreen")))
        if value is not None:
            return value
    return None


def card_title(card) -> str:
    """Nombre del producto de una tarjeta. Algunas (moda, deporte) traen dos <h2>: el primero es solo la marca
    y el segundo el nombre completo, asi que se elige el mas largo; si aun queda un nombre de 1-2 palabras,
    se prueba con el texto alternativo de la imagen."""
    candidates = []
    for h2 in card.select("h2"):
        text = (h2.get("aria-label") or h2.get_text(" ", strip=True) or "").strip()
        if text:
            candidates.append(text)
    title = max(candidates, key=len, default="")
    if len(title.split()) <= 2:
        img = card.select_one("img.s-image")
        alt = ((img.get("alt") if img else "") or "").strip()
        if len(alt.split()) > len(title.split()) and alt.lower().startswith(title.lower()):
            title = alt
    return title


def parse_results(html: str) -> list[Product]:
    soup = BeautifulSoup(html, "html.parser")
    products: list[Product] = []
    for card in soup.select('div[data-component-type="s-search-result"][data-asin]'):
        asin = (card.get("data-asin") or "").strip()
        if not re.fullmatch(r"[A-Z0-9]{10}", asin):
            continue
        title = card_title(card)
        price = parse_price(_text(card.select_one("span.a-price:not(.a-text-price) span.a-offscreen")))
        old_price = parse_old_price(card)

        rating_el = card.select_one("span.a-icon-alt") or card.select_one('[aria-label*="de 5 estrellas"]')
        rating = parse_rating(_text(rating_el))

        reviews = None
        for selector in (
            "span.s-underline-text",
            'a[href*="customerReviews"] span',
            'span[aria-label*="valoraciones"]',
        ):
            reviews = parse_count(_text(card.select_one(selector)))
            if reviews is not None:
                break

        img = card.select_one("img.s-image")
        sponsored = card.select_one(
            ".puis-sponsored-label-text, .s-sponsored-label-text, [aria-label*='Patrocinado']"
        ) is not None

        products.append(
            Product(
                asin=asin,
                title=title,
                price=price,
                old_price=old_price,
                rating=rating,
                reviews=reviews,
                image=img.get("src") if img else None,
                sponsored=sponsored,
            )
        )
    return products


def is_blocked(html: str, n_results: int) -> bool:
    return n_results == 0 and any(marker in html for marker in BLOCK_MARKERS)


# --------------------------------------------------------------------------
# Red
# --------------------------------------------------------------------------


class Blocked(Exception):
    pass


class LocationError(Exception):
    """No se ha podido fijar la entrega en España: es mejor no publicar que publicar precios sin IVA."""


TRANSIENT_RE = re.compile(r"^(HTTP (5\d\d|429)|error de red|sin respuesta)")
RETRY_PAUSE = (20, 40)  # segundos de pausa antes de probar otra categoria tras un error pasajero de Amazon


def transient(exc: Exception) -> bool:
    """Error pasajero de Amazon (503, 429, red): probar otra busqueda puede funcionar. Un captcha no."""
    return bool(TRANSIENT_RE.match(str(exc)))


def apply_profile(session: requests.Session, avoid: str | None = None) -> str:
    """Pone en la sesion un perfil completo de cabeceras distinto al actual y devuelve su User-Agent."""
    pool = [p for p in HEADER_PROFILES if p["User-Agent"] != avoid] or HEADER_PROFILES
    profile = random.choice(pool)
    session.headers.clear()
    session.headers.update(profile)
    session.headers["Referer"] = BASE + "/"
    return profile["User-Agent"]


def make_session() -> requests.Session:
    s = requests.Session()
    apply_profile(s)
    return s


def rotate_profile(session: requests.Session) -> None:
    """Cambia a otro perfil de cabeceras (se llama tras un fallo). Las cookies se conservan."""
    headers = getattr(session, "headers", None)
    if headers is None or not hasattr(headers, "clear"):  # sesiones simuladas en las pruebas
        return
    apply_profile(session, avoid=headers.get("User-Agent"))


def fetch(session: requests.Session, url: str, retries: int = 3) -> str:
    last = "sin respuesta"
    for attempt in range(1, retries + 1):
        try:
            r = session.get(url, timeout=20)
        except requests.RequestException as exc:
            last = f"error de red ({type(exc).__name__})"
        else:
            if r.status_code == 200:
                return follow_refresh(session, r.text, url)
            last = f"HTTP {r.status_code}"
        log.warning("Amazon: %s, intento %d/%d", last, attempt, retries)
        if attempt < retries:
            # tras un 503/429/etc. se cambia de perfil y se espera mas: insistir igual solo empeora
            rotate_profile(session)
            sleep(random.uniform(5, 10) * attempt)
    raise Blocked(last)


REFRESH_RE = re.compile(r"""http-equiv=["']refresh["']\s+content="(\d+);\s*URL='?([^"']+)""", re.I)


def follow_refresh(session: requests.Session, text: str, referer: str, hops: int = 3) -> str:
    """Amazon a veces responde con una pagina corta que redirige a los pocos segundos."""
    for _ in range(hops):
        m = REFRESH_RE.search(text)
        if not m or len(text) > 20000:
            break
        sleep(int(m.group(1)) + 1)
        try:
            r = session.get(
                urljoin(BASE + "/", unescape(m.group(2))), headers={"Referer": referer}, timeout=20
            )
        except requests.RequestException as exc:
            raise Blocked(f"error de red ({type(exc).__name__})") from None
        if r.status_code != 200:
            raise Blocked(f"HTTP {r.status_code}")
        text = r.text
    return text


# --------------------------------------------------------------------------
# Ubicacion de entrega (precios con IVA)
# --------------------------------------------------------------------------

LOCATION_MODAL = "#nav-global-location-data-modal-action"
ADDRESS_CHANGE = BASE + "/portal-migration/hz/glow/address-change?actionSource=glow"


def location_ok(html: str, postal_code: str) -> bool:
    """True si el 'Enviar a' de la pagina muestra el codigo postal pedido."""
    el = BeautifulSoup(html, "html.parser").find(id="glow-ingress-line2")
    return bool(el and postal_code in el.get_text())


def set_location(session: requests.Session, referer: str, page_html: str, postal_code: str) -> None:
    """Fija el codigo postal de entrega en la sesion, como hace la ventana 'Enviar a' de la web."""
    el = BeautifulSoup(page_html, "html.parser").select_one(LOCATION_MODAL)
    if el is None or not el.get("data-a-modal"):
        raise LocationError("no se encuentra el selector de ubicacion en la pagina")
    try:
        modal = json.loads(el["data-a-modal"])
    except ValueError:
        raise LocationError("selector de ubicacion ilegible") from None
    token = (modal.get("ajaxHeaders") or {}).get("anti-csrftoken-a2z")
    modal_url = modal.get("url")
    if not token or not modal_url:
        raise LocationError("faltan el token o la direccion de la ventana de ubicacion")

    xhr = {
        "Accept": "*/*",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": BASE,
        "Referer": referer,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        sleep(random.uniform(2, 4))
        r = session.get(
            urljoin(BASE + "/", modal_url),
            headers={**xhr, "Accept": "text/html,*/*", "anti-csrftoken-a2z": token},
            timeout=20,
        )
        r.raise_for_status()
        m = re.search(r'"?CSRF_TOKEN"?\s*[:=]\s*"([^"]+)"', unescape(r.text))
        post_token = m.group(1) if m else token

        query = {k: v[0] for k, v in parse_qs(urlparse(modal_url).query).items()}
        payload = {
            "locationType": "LOCATION_INPUT",
            "zipCode": postal_code,
            "storeContext": query.get("storeContext", "generic"),
            "deviceType": "web",
            "pageType": query.get("pageType", "Gateway"),
            "actionSource": "glow",
        }
        sleep(random.uniform(2, 4))
        r2 = session.post(
            ADDRESS_CHANGE, json=payload, headers={**xhr, "anti-csrftoken-a2z": post_token}, timeout=20
        )
        r2.raise_for_status()
        try:
            data = r2.json()
        except ValueError:
            snippet = BeautifulSoup(r2.text, "html.parser").get_text(" ", strip=True)[:120]
            ctype = r2.headers.get("content-type", "?")
            raise LocationError(
                f"respuesta no JSON al fijar la ubicacion (HTTP {r2.status_code}, {ctype}, "
                f"{len(r2.text)} bytes: {snippet!r})"
            ) from None
    except (requests.RequestException, ValueError) as exc:
        raise LocationError(f"fallo al fijar la ubicacion ({type(exc).__name__})") from None
    if not isinstance(data, dict) or data.get("isAddressUpdated") != 1:
        raise LocationError("Amazon no confirmo el cambio de codigo postal")
    if (data.get("address") or {}).get("countryCode") != "ES":
        raise LocationError("Amazon no acepto el codigo postal como direccion de España")


def search_urls(ch: Channel) -> list[str]:
    urls: list[str] = []
    for q in ch.queries:
        for page in range(1, ch.pages + 1):
            urls.append(f"{BASE}/s?k={quote_plus(q)}&page={page}{ch.search_params}")
    for url in ch.urls:
        for page in range(1, ch.pages + 1):
            if page == 1:
                urls.append(url)
            else:
                urls.append(url + ("&" if "?" in url else "?") + f"page={page}")
    return urls


DEALS_PARAM = "&i=todays-deals"  # departamento "Ofertas" de Amazon.es, en una busqueda normal


def deals_url(url: str) -> str | None:
    """La misma busqueda dentro del departamento Ofertas, o None si la direccion no se puede adaptar."""
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    if parsed.path != "/s" or "k" not in query or "i" in query or "rh" in query:
        return None  # no es una busqueda por texto, ya lleva departamento o filtros que no se pueden mezclar
    return url + DEALS_PARAM


def deals_urls(ch: Channel) -> list[str]:
    """Busquedas en el departamento Ofertas (vacio si 'deals_search' esta apagado)."""
    if not ch.deals_search:
        return []
    urls: list[str] = []
    for q in ch.queries:
        for page in range(1, ch.pages + 1):
            urls.append(f"{BASE}/s?k={quote_plus(q)}&page={page}{ch.search_params}{DEALS_PARAM}")
    for url in ch.urls:
        base = deals_url(url)
        if base is None:
            continue
        for page in range(1, ch.pages + 1):
            urls.append(base if page == 1 else base + f"&page={page}")
    return urls


LOCATION_ATTEMPTS = 3  # veces que se intenta fijar el codigo postal antes de rendirse


def collect(
    ch: Channel, html_file: Path | None = None, session: requests.Session | None = None
) -> list[Product]:
    if html_file is not None:
        return parse_results(html_file.read_text(encoding="utf-8"))
    session = session or make_session()
    found: dict[str, Product] = {}
    # las busquedas de Ofertas van despues y son un extra: un solo intento, y si fallan se sigue sin ellas
    plan = [(u, False) for u in search_urls(ch)] + [(u, True) for u in deals_urls(ch)]
    primary_error: Blocked | None = None  # la busqueda normal fallo y se intenta con la de Ofertas
    for i, (url, optional) in enumerate(plan):
        if i:
            sleep(random.uniform(2, 5))
        if optional:
            try:
                # un solo intento si la normal ya dio resultados; dos si la de Ofertas es lo unico que queda
                html = fetch(session, url, retries=2 if primary_error else 1)
            except Blocked as exc:
                log.info("%s: la busqueda de ofertas no respondio (%s); se sigue sin ella", ch.name, exc)
                continue
        else:
            try:
                html = fetch(session, url)
            except Blocked as exc:
                if not any(opt for _, opt in plan[i + 1:]):
                    raise  # no hay otra pagina que probar
                primary_error = exc
                log.warning("%s: la busqueda normal no respondio (%s); se prueba la de ofertas", ch.name, exc)
                continue
        results = parse_results(html)
        if is_blocked(html, len(results)):
            raise Blocked("captcha o bloqueo")
        if ch.require_spain and not location_ok(html, ch.postal_code):
            for attempt in range(1, LOCATION_ATTEMPTS + 1):
                log.info("%s: la entrega no esta en España; fijando CP %s (intento %d)", ch.name, ch.postal_code, attempt)
                try:
                    set_location(session, url, html, ch.postal_code)
                    sleep(random.uniform(2, 4))
                    html = fetch(session, url)
                    results = parse_results(html)
                    if is_blocked(html, len(results)):
                        raise Blocked("captcha o bloqueo")
                    if not location_ok(html, ch.postal_code):
                        raise LocationError("tras fijar el codigo postal la pagina sigue sin mostrar España")
                    break
                except LocationError as exc:
                    if attempt == LOCATION_ATTEMPTS:
                        raise
                    log.info("%s: intento %d fallido (%s); se reintenta", ch.name, attempt, exc)
                    sleep(random.uniform(5, 10))
                    html = fetch(session, url)
        log.info("%s: %d productos en la busqueda %d de %d%s", ch.name, len(results), i + 1, len(plan),
                 " (ofertas)" if optional else "")
        for p in results:
            known = found.get(p.asin)
            if known is None:
                p.via = "ofertas" if optional else "busqueda"
                found[p.asin] = p
            elif optional and known.via == "busqueda":
                known.via = "ambas"  # ya salia en la busqueda normal y tambien esta en Ofertas
    if primary_error is not None and not found:
        raise primary_error
    return list(found.values())


# --------------------------------------------------------------------------
# Antiguedad del producto: descarta altas recientes con precio recomendado inflado
# --------------------------------------------------------------------------

SPANISH_MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
LISTING_LABELS = ("Producto en Amazon.es desde", "Fecha de primera disponibilidad", "Disponible en Amazon.es desde")
NEW_BADGE = "Nuevo en Amazon"  # etiqueta 'Nuevo en Amazon en el ultimo mes' de la ficha
NEW_BADGE_AGE_DAYS = 29       # la etiqueta solo dice 'menos de un mes'
MAX_PAGE_CHECKS = 6           # fichas que se miran como maximo en cada ejecucion
REJECT_DAYS = 7               # cuanto se recuerda un descarte antes de volver a mirar el producto


def parse_spanish_date(text: str) -> date | None:
    """'12 de octubre de 2026' / '3 noviembre 2025' -> date"""
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?([A-Za-zÁÉÍÓÚáéíóú]+)\s+(?:de\s+)?(\d{4})", text)
    if not m:
        return None
    month = SPANISH_MONTHS.get(m.group(2).lower())
    if not month:
        return None
    try:
        return date(int(m.group(3)), month, int(m.group(1)))
    except ValueError:
        return None


def listing_age_days(html: str, today: date) -> int | None:
    """Dias desde que el producto esta en Amazon.es segun su ficha, o None si no se puede saber."""
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    for label in LISTING_LABELS:
        idx = text.find(label)
        if idx >= 0:
            listed = parse_spanish_date(text[idx + len(label): idx + len(label) + 60])
            if listed:
                return (today - listed).days
    if NEW_BADGE in text:
        return NEW_BADGE_AGE_DAYS
    return None


DATE_RE = re.compile(r"\d{1,2}\s+(?:de\s+)?[A-Za-zÁÉÍÓÚáéíóú]{4,10}\s+(?:de\s+)?\d{4}")


def date_hints(html: str, limit: int = 4) -> list[str]:
    """Fechas que aparecen en la ficha con el texto que las precede (para ajustar las etiquetas)."""
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    hints = []
    for m in DATE_RE.finditer(text):
        if parse_spanish_date(m.group(0)):
            hints.append(text[max(0, m.start() - 50): m.end()])
        if len(hints) >= limit:
            break
    return hints


HISTORY_RE = re.compile(
    r"ha variado entre\s*([\d.,]+)\s*€\s*y\s*([\d.,]+)\s*€", re.I
)
HISTORY_DAYS_RE = re.compile(r"[ÚúUu]ltimos\s+(\d+)\s+d[ií]as", re.I)


def price_history(html: str) -> tuple[float, float, int | None] | None:
    """(minimo, maximo, dias) del bloque 'Historial de precios' de la ficha, o None si no esta."""
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    m = HISTORY_RE.search(text)
    if not m:
        return None
    lo, hi = parse_price(m.group(1)), parse_price(m.group(2))
    if lo is None or hi is None:
        return None
    before = text[max(0, m.start() - 160): m.start()]
    days = HISTORY_DAYS_RE.findall(before)
    return min(lo, hi), max(lo, hi), int(days[-1]) if days else None


LOW30_RE = re.compile(r"precio m[aá]s bajo de los [úu]ltimos\s+(\d+)\s+d[ií]as\s*:?\s*([\d.,]+)\s*€", re.I)
MEDIAN_RE = re.compile(r"precio mediano\s*:?\s*([\d.,]+)\s*€", re.I)
REF_WHY = "referencia"          # los descartes por precio de referencia empiezan con esta palabra
PRICE_REJECT_DAYS = 1           # y se olvidan pronto: si el precio baja de verdad, el producto vuelve a valer


def price_reference(html: str) -> dict:
    """Precios de referencia reales de la ficha: {'low30': minimo de 30 dias, 'median': precio mediano}.

    Solo trae las claves que la ficha muestra (Amazon no las enseña en todos los productos).
    """
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    ref = {}
    m = LOW30_RE.search(text)
    if m and parse_price(m.group(2)):
        ref["low30"] = parse_price(m.group(2))
    m = MEDIAN_RE.search(text)
    if m and parse_price(m.group(1)):
        ref["median"] = parse_price(m.group(1))
    if "low30" not in ref:  # otras fichas solo traen la frase "ha variado entre X y Y" de los ultimos 30 dias
        hist = price_history(html)
        if hist and hist[2] in (None, 30):
            ref["low30"] = hist[0]
    return ref


def own_reference_why(ref: dict | None, price: float, tolerance: int) -> str:
    """Motivo de rechazo segun el historial propio de precios, o '' si no hay objecion (o no hay datos)."""
    if not ref:
        return ""
    limit = 1 + tolerance / 100
    for key, label in (("low30", "minimo de 30 dias"), ("median", "precio mediano")):
        if price > ref[key] * limit:
            over = round((price / ref[key] - 1) * 100)
            extra = f", visto hace {ref['low_ago']} dias" if key == "low30" and ref["low_ago"] else ""
            return (
                f"{REF_WHY}: historial propio, {label} {fmt_eur(ref[key])}{extra}, hoy {fmt_eur(price)} "
                f"({over}% por encima); el descuento es solo contra el PVPR"
            )
    return ""


def listing_ok(
    session: requests.Session, p: Product, ch: Channel, today: date, own: dict | None = None
) -> tuple[bool, str]:
    """Mira la ficha: descarta altas recientes y descuentos que el historial de precios desmiente.

    'own' es la referencia del historial propio (pricehist.reference). Si la ficha no trae la informacion,
    acepta el producto y lo anota en el log; con price_check 'strict' lo acepta solo si 'own' lo respalda.
    """
    if ch.price_check != "off":
        why = own_reference_why(own, p.price, ch.price_tolerance)
        if why:  # el historial propio ya lo desmiente: se ahorra descargar la ficha
            return False, why
    sleep(random.uniform(2, 4))
    html = fetch(session, f"{BASE}/dp/{p.asin}")

    if ch.min_listing_days > 0:
        age = listing_age_days(html, today)
        if age is not None and age < ch.min_listing_days:
            return False, f"alta hace {age} dias"

    if ch.min_history_drop > 0:
        hist = price_history(html)
        if hist is None:
            log.info("%s: %s sin historial de precios en la ficha; se acepta (%d bytes)", ch.name, p.asin, len(html))
        else:
            lo, hi, days = hist
            hi = max(hi, p.price)
            drop = round((1 - p.price / hi) * 100)
            span = f"{days} dias" if days else "el periodo"
            if drop < ch.min_history_drop:
                return False, (
                    f"precio habitual: entre {fmt_eur(lo)} y {fmt_eur(hi)} en {span}; "
                    f"hoy solo {drop}% menos que el maximo"
                )

    if ch.price_check != "off":
        ref = price_reference(html)
        if not ref and own:
            log.info("%s: %s sin referencia en la ficha; lo respalda el historial propio (minimo %s, mediana %s, "
                     "%d dias vistos en %d)", ch.name, p.asin, fmt_eur(own["low30"]), fmt_eur(own["median"]),
                     own["seen"], own["span"])
        elif not ref:
            if ch.price_check == "strict":
                return False, f"{REF_WHY}: la ficha no trae precio de referencia"
            log.info("%s: %s sin precio de referencia en la ficha; se acepta (%d bytes, historial: %s)",
                     ch.name, p.asin, len(html), "si" if "Historial de precios" in html else "no")
        else:
            log.info("%s: %s precio %s, referencia de la ficha: %s", ch.name, p.asin, fmt_eur(p.price),
                     ", ".join(f"{k} {fmt_eur(v)}" for k, v in ref.items()))
            limit = 1 + ch.price_tolerance / 100
            for key, label in (("low30", "minimo de 30 dias"), ("median", "precio mediano")):
                if key in ref and p.price > ref[key] * limit:
                    over = round((p.price / ref[key] - 1) * 100)
                    return False, (
                        f"{REF_WHY}: {label} {fmt_eur(ref[key])}, hoy {fmt_eur(p.price)} "
                        f"({over}% por encima); el descuento es solo contra el PVPR"
                    )
    return True, ""


# --------------------------------------------------------------------------
# Seleccion y anti-duplicados
# --------------------------------------------------------------------------


def filter_steps(ch: Channel) -> list[tuple[str, callable]]:
    """Filtros en orden. Los usan 'eligible' y el embudo del log, para que nunca se desincronicen."""
    steps = [
        ("con precio", lambda p: bool(p.title and p.price)),
        ("no patrocinados", lambda p: not (ch.skip_sponsored and p.sponsored)),
    ]
    if ch.min_discount > 0:
        steps.append(("con precio anterior", lambda p: p.discount > 0))
    steps.append((f"con >={ch.min_discount}% dto", lambda p: p.discount >= ch.min_discount))
    if ch.max_discount:
        steps.append((f"con <={ch.max_discount}% dto", lambda p: p.discount <= ch.max_discount))
    steps += [
        (
            "en rango de precio",
            lambda p: p.price >= ch.min_price and not (ch.max_price and p.price > ch.max_price),
        ),
        (
            f"con nota >={ch.min_rating}",
            lambda p: not ch.min_rating or (p.rating is not None and p.rating >= ch.min_rating),
        ),
        (
            f"con >={ch.min_reviews} valoraciones",
            lambda p: not ch.min_reviews or (p.reviews is not None and p.reviews >= ch.min_reviews),
        ),
    ]
    return steps


def eligible(p: Product, ch: Channel) -> bool:
    return all(keep(p) for _, keep in filter_steps(ch))


def funnel(products: list[Product], ch: Channel, state: dict, skip: frozenset | set = frozenset(),
           now: datetime | None = None) -> str:
    """Resume cuantos productos sobreviven a cada filtro: 'N leidos -> N con precio -> ...'."""
    parts = [f"{len(products)} leidos"]
    current = products
    for label, keep in filter_steps(ch):
        current = [p for p in current if keep(p)]
        parts.append(f"{len(current)} {label}")
    parts.append(f"{len(pick(current, ch, state, limit=len(current) or 1, skip=skip, now=now))} nuevos")
    return " -> ".join(parts)


def explain(products: list[Product], ch: Channel, state: dict, skip=frozenset(), chosen=(),
            now: datetime | None = None) -> list[tuple[Product, str]]:
    """Para cada producto leido, el motivo por el que se descarta (o 'candidato' / 'elegido')."""
    steps = filter_steps(ch)
    reasons: dict[str, str] = {}
    survivors: list[Product] = []
    for p in products:
        for label, keep in steps:
            if not keep(p):
                reasons[p.asin] = f"no cumple: {label}"
                break
        else:
            survivors.append(p)
    fresh = {p.asin for p in pick(survivors, ch, state, limit=len(survivors) or 1, skip=skip, now=now)}
    picked = {p.asin for p in chosen}
    for p in survivors:
        if p.asin in picked:
            reasons[p.asin] = "elegido"
        elif already_posted(p, state, ch, now):
            reasons[p.asin] = "ya publicado"
        elif p.asin in skip:
            detail = skip[p.asin].get("why", "") if isinstance(skip, dict) else ""
            source = "el historial propio" if "historial propio" in detail else "la ficha"
            reasons[p.asin] = f"descartado por {source}: {detail}".strip(": ")
        elif p.asin not in fresh:
            kinds = recent_kind_titles(state, ch, now)
            kind = any(a != p.asin and same_kind(p.title, t) for a, t in kinds)
            reasons[p.asin] = ("mismo tipo que algo publicado hace poco" if kind and not any(
                similar(p.title, v.get("title", ""), ch.similarity) for v in state.values()
            ) else "parecido a otro ya publicado")
        else:
            reasons[p.asin] = "candidato (no elegido esta vez)"
    return [(p, reasons[p.asin]) for p in products]


def write_report(path: Path, rows: list[tuple]) -> None:
    """CSV con todos los productos leidos y su motivo; se abre con Excel."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["asin", "categoria", "motivo", "descuento_%", "precio", "pvpr", "nota", "valoraciones", "titulo"])
        for p, why, *cat in sorted(rows, key=lambda r: (r[2] if len(r) > 2 else "", r[1])):
            w.writerow([p.asin, cat[0] if cat else "", why, p.discount, p.price, p.old_price, p.rating,
                        p.reviews, p.title[:120]])


def score(p: Product) -> float:
    rating = (p.rating or 4.0) / 5
    return p.discount * rating * (1 + math.log10(1 + (p.reviews or 0)))


def _tokens(title: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9áéíóúüñ]+", title.lower()) if len(t) > 2}


def similar(a: str, b: str, threshold: float) -> bool:
    """True si dos titulos parecen el mismo producto (por ejemplo, en otro color o talla)."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    common = len(ta & tb)
    if common / len(ta | tb) >= threshold:
        return True
    # una variante suele ser el mismo titulo con una o dos palabras cambiadas
    smaller = min(len(ta), len(tb))
    return smaller >= 4 and common / smaller >= 0.8


KIND_NOISE = frozenset({
    "pack", "unidades", "unidad", "pulgadas", "para", "con", "sin", "los", "las", "del", "color", "colores",
    "negro", "negra", "blanco", "blanca", "azul", "rojo", "gris", "plata", "set", "juego", "kit", "nuevo", "nueva",
    "compatible", "universal", "mejor", "alta", "calidad", "pro", "plus", "max", "mini", "ultra",
})
KIND_SHARED = 2  # palabras del tipo de producto (sin la marca) que tienen que coincidir


def kind_words(title: str) -> set[str]:
    """Palabras que dicen QUE es el producto (protector, pantalla, funda...): sin marca, cifras ni palabras de relleno."""
    words = re.findall(r"[a-záéíóúüñ0-9]+", title.lower())
    return {w for w in words[1:] if len(w) > 3 and not any(c.isdigit() for c in w) and w not in KIND_NOISE}


def same_kind(a: str, b: str) -> bool:
    """True si son productos del mismo tipo aunque sean de otro modelo (dos protectores de pantalla de moviles distintos)."""
    return len(kind_words(a) & kind_words(b)) >= KIND_SHARED


def recent_kind_titles(posted: dict, ch: Channel, now: datetime | None) -> list[tuple[str, str]]:
    """(asin, titulo) de lo publicado en las ultimas same_kind_hours horas."""
    if not ch.same_kind_hours or now is None:
        return []
    cutoff = now - timedelta(hours=ch.same_kind_hours)
    return [(a, v.get("title", "")) for a, v in posted.items()
            if isinstance(v, dict) and v.get("title") and _ts(v) > cutoff]


def pick(
    products: list[Product],
    ch: Channel,
    state: dict,
    limit: int | None = None,
    skip: frozenset | set = frozenset(),
    now: datetime | None = None,
) -> list[Product]:
    """Mejores ofertas que cumplen los filtros y no se han publicado (ni una variante parecida).

    'skip' son los ASIN descartados hace poco (por ejemplo, por ser altas muy recientes).
    Con 'now', un producto ya publicado vuelve a valer si ha bajado bastante (ver repost_ok).
    """
    limit = ch.max_posts if limit is None else limit
    recent = [(a, v.get("title", "")) for a, v in state.items()]
    kinds = recent_kind_titles(state, ch, now)
    use_kinds = bool(ch.same_kind_hours) and now is not None
    chosen: list[Product] = []
    for p in sorted((p for p in products if eligible(p, ch)), key=score, reverse=True):
        if already_posted(p, state, ch, now) or p.asin in skip:
            continue
        # el propio producto no cuenta como 'variante parecida' de si mismo
        if any(a != p.asin and similar(p.title, t, ch.similarity) for a, t in recent):
            continue
        if any(a != p.asin and same_kind(p.title, t) for a, t in kinds):
            continue
        if p.asin in state:
            p.before = state[p.asin].get("p")
        chosen.append(p)
        recent.append((p.asin, p.title))
        if use_kinds:
            kinds.append((p.asin, p.title))
        if len(chosen) >= limit:
            break
    return chosen


def repost_ok(p: Product, entry: dict, ch: Channel, now: datetime | None) -> bool:
    """¿Puede repetirse ya? Solo si ha bajado al menos repost_drop % desde la ultima vez
    y han pasado repost_min_days dias."""
    if not ch.repost_drop or now is None or not p.price:
        return False
    old = entry.get("p")
    if not isinstance(old, (int, float)) or old <= 0:
        return False
    if now - _ts(entry) < timedelta(days=ch.repost_min_days):
        return False
    return p.price <= old * (1 - ch.repost_drop / 100) + 0.005


def already_posted(p: Product, state: dict, ch: Channel, now: datetime | None = None) -> bool:
    """Publicado dentro de la ventana de repeticion y sin una bajada que justifique repetirlo."""
    entry = state.get(p.asin)
    return isinstance(entry, dict) and not repost_ok(p, entry, ch, now)


def _ts(entry: dict) -> datetime:
    try:
        dt = datetime.fromisoformat(entry["t"])
    except (KeyError, TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _read_state_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_state(path: Path, repeat_days: int, now: datetime) -> dict:
    """Ofertas ya publicadas dentro de la ventana de repeticion (acepta el formato antiguo, plano)."""
    data = _read_state_file(path)
    posted = data["posted"] if isinstance(data.get("posted"), dict) else data
    cutoff = now - timedelta(days=repeat_days)
    return {a: v for a, v in posted.items() if isinstance(v, dict) and _ts(v) > cutoff}


def load_rejected(path: Path, now: datetime) -> dict:
    """Productos descartados hace menos de REJECT_DAYS dias."""
    rejected = _read_state_file(path).get("rejected")
    if not isinstance(rejected, dict):
        return {}
    def alive(v: dict) -> bool:
        days = PRICE_REJECT_DAYS if str(v.get("why", "")).startswith(REF_WHY) else REJECT_DAYS
        return _ts(v) > now - timedelta(days=days)
    return {a: v for a, v in rejected.items() if isinstance(v, dict) and alive(v)}


def load_next_at(path: Path) -> datetime | None:
    """Momento a partir del cual toca la siguiente publicacion."""
    raw = _read_state_file(path).get("next_at")
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_cats(path: Path) -> dict:
    """Cuando se visito por ultima vez cada categoria (nombre -> ISO)."""
    cats = _read_state_file(path).get("cats")
    return {k: v for k, v in cats.items() if isinstance(v, str)} if isinstance(cats, dict) else {}


def load_problem(path: Path) -> dict:
    """Contadores de fallos seguidos y cuando se envio el ultimo aviso."""
    problem = _read_state_file(path).get("problem")
    return dict(problem) if isinstance(problem, dict) else {}


def set_state_key(path: Path, key: str, value) -> None:
    """Cambia una sola clave del archivo de estado sin tocar el resto."""
    data = _read_state_file(path)
    if "posted" not in data:  # formato antiguo (plano): se conserva como 'posted'
        data = {"posted": data}
    data[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def save_state(
    path: Path,
    posted: dict,
    next_at: datetime | None = None,
    rejected: dict | None = None,
    cats: dict | None = None,
    problem: dict | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    managed = ("next_at", "posted", "rejected", "cats", "problem", "summary_day")
    extra = {k: v for k, v in _read_state_file(path).items() if k not in managed and k != "posted"}
    data = {
        **extra,
        "next_at": next_at.isoformat() if next_at else None,
        "posted": posted,
        "rejected": rejected or {},
        "cats": load_cats(path) if cats is None else cats,
        "problem": load_problem(path) if problem is None else problem,
        "summary_day": _read_state_file(path).get("summary_day"),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------
# Mensaje y Telegram
# --------------------------------------------------------------------------


def fmt_eur(value: float) -> str:
    """1299.9 -> '1.299,90€' ; 23.0 -> '23€'"""
    s = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if s.endswith(",00"):
        s = s[:-3]
    return f"{s}€"


def affiliate_url(asin: str, tag: str | None) -> str:
    url = f"{BASE}/dp/{asin}"
    return f"{url}?tag={tag}" if tag else url


def full_size_image(url: str | None) -> str | None:
    if not url:
        return None
    return re.sub(r"\._[A-Za-z0-9_,%-]+_\.", ".", url)


def to_square_jpeg(data: bytes, size: int = PHOTO_SIZE, margin: int = PHOTO_MARGIN) -> bytes:
    """Centra la foto sobre un lienzo blanco size x size, sin recortarla ni deformarla."""
    with Image.open(io.BytesIO(data)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, "white")
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        else:
            img = img.convert("RGB")
        inner = size - 2 * margin
        scale = min(inner / img.width, inner / img.height)
        resized = img.resize(
            (max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS
        )
    canvas = Image.new("RGB", (size, size), "white")
    canvas.paste(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()


def prepare_image(url: str | None) -> bytes | None:
    """Descarga la foto del producto y la devuelve como JPEG cuadrado, o None si algo falla."""
    if not url:
        return None
    host = urlparse(url).hostname or ""
    if urlparse(url).scheme != "https" or not host.endswith(IMAGE_HOST_SUFFIXES):
        log.warning("Imagen ignorada: servidor no permitido (%s)", host or "?")
        return None
    try:
        r = requests.get(url, timeout=20, headers={"Referer": BASE + "/"})
        r.raise_for_status()
        data = r.content
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("imagen demasiado grande")
        return to_square_jpeg(data)
    except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError) as exc:
        log.warning("No se pudo preparar la imagen (%s); se usara la original", type(exc).__name__)
        return None


STORE_NAMES = {"POWERPLANET": "PowerPlanet", "ALIEXPRESS": "AliExpress"}


def build_caption(p: Product, url: str, ch: Channel, category: dict | None = None) -> str:
    title = p.title if len(p.title) <= 110 else p.title[:107].rstrip() + "…"
    lines = []
    if category:
        header = " ".join(x for x in (category.get("emoji"), category["nombre"]) if x)
        lines += [f"<b>{escape(header)}</b>", ""]
    lines += [f"🔥 <b>{escape(title)}</b>", ""]
    if p.old_price and p.discount:
        lines.append(f"PVPR: <s>{fmt_eur(p.old_price)}</s>")
        lines.append(f"Ahora: {fmt_eur(p.price)}")
        lines.append(f"−{p.discount} % · Diferencia {fmt_eur(round(p.old_price - p.price, 2))}")
    else:
        lines.append(f"Ahora: {fmt_eur(p.price)}")
    if p.before and p.price and p.before > p.price:
        lines.append(f"📉 Ha bajado desde que la publicamos: antes {fmt_eur(p.before)}")
    if p.rating:
        lines.append("")
        rating_line = f"⭐ {str(p.rating).replace('.', ',')}/5"
        if p.reviews:
            rating_line += f" · {p.reviews:,}".replace(",", ".") + " valoraciones"
        lines.append(rating_line)
    store = p.store or ch.store
    shop = STORE_NAMES.get(p.store, "Amazon")
    lines += ["", f'👉 <a href="{escape(p.url or url, quote=True)}">Ver en {shop}</a>']
    if store:
        lines += ["", f"🌐 {escape(store)}"]
    if p.store:  # Awin y AliExpress piden marcar la publicidad
        lines += ["", "#publicidad"]
    if ch.footer:
        lines += ["", f"<i>{escape(ch.footer)}</i>"]
    return "\n".join(lines)


class TelegramError(Exception):
    """Fallo al hablar con Telegram. 'ambiguous' = puede que el mensaje SI se haya entregado
    (tiempo agotado, conexion cortada o error 5xx tras enviarlo): reenviarlo duplicaria la oferta."""

    def __init__(self, message: str, ambiguous: bool = False):
        super().__init__(message)
        self.ambiguous = ambiguous


def _never_sent(exc: requests.RequestException) -> bool:
    """True si la peticion ni siquiera llego a salir (no se pudo conectar)."""
    if isinstance(exc, requests.ConnectTimeout):
        return True
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    return type(reason).__name__ in ("NewConnectionError", "NameResolutionError", "ConnectTimeoutError")


def tg_call(method: str, token: str, data: dict, retries: int = 2, files: dict | None = None) -> dict | None:
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    for attempt in range(retries + 1):
        try:
            r = requests.post(url, data=data, files=files, timeout=60 if files else 20)
        except requests.RequestException as exc:
            # 'from None': la excepcion original contiene la URL con el token
            raise TelegramError(
                f"{method}: error de red ({type(exc).__name__})", ambiguous=not _never_sent(exc)
            ) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code == 429 and attempt < retries:
            wait = (body.get("parameters") or {}).get("retry_after", 5)
            sleep(min(int(wait), 30))
            continue
        if not r.ok:
            raise TelegramError(
                f"{method}: HTTP {r.status_code} {scrub(str(body.get('description', '')))}",
                ambiguous=r.status_code >= 500,
            )
        return body


def send_deal(
    token: str,
    chat_id: str,
    caption: str,
    photo: bytes | None,
    photo_url: str | None = None,
    markup: dict | None = None,
) -> int | None:
    """Prefiere la foto cuadrada subida como archivo; si falla, la URL original; si no, solo texto.

    'markup' son los botones bajo el mensaje. Devuelve el id del mensaje publicado, si Telegram lo da.
    """
    base = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
    if markup:
        base["reply_markup"] = json.dumps(markup)

    def message_id(body):
        return ((body or {}).get("result") or {}).get("message_id")

    if photo:
        try:
            return message_id(
                tg_call("sendPhoto", token, base, files={"photo": ("oferta.jpg", photo, "image/jpeg")})
            )
        except TelegramError as exc:
            if exc.ambiguous:  # puede estar ya publicado: no se prueba otra via
                raise
            log.warning("sendPhoto con archivo fallo (%s)", exc)
    if photo_url:
        try:
            return message_id(tg_call("sendPhoto", token, {**base, "photo": photo_url}))
        except TelegramError as exc:
            if exc.ambiguous:
                raise
            log.warning("sendPhoto con URL fallo (%s); envio solo texto", exc)
    text = {"chat_id": chat_id, "text": caption, "parse_mode": "HTML"}
    if markup:
        text["reply_markup"] = json.dumps(markup)
    return message_id(tg_call("sendMessage", token, text))


def build_keyboard(ch: Channel, asin: str, tag: str | None, likes: int = 0, url: str | None = None,
                   store: str | None = None) -> dict:
    """Botones bajo el mensaje: [👍 N] [tu web] y debajo [VER EN <TIENDA>]."""
    rows = []
    first = []
    if ch.vote_button:
        first.append({"text": f"👍 {likes}", "callback_data": "like"})
    if ch.website_url:
        label = ch.website_label or re.sub(r"^https?://", "", ch.website_url).rstrip("/")
        first.append({"text": label, "url": ch.website_url})
    if first:
        rows.append(first)
    shop = store or ch.store
    rows.append([{"text": f"VER EN {shop}" if shop else "VER OFERTA", "url": url or affiliate_url(asin, tag)}])
    return {"inline_keyboard": rows}


def voter_hash(token: str, user_id) -> str:
    """Identificador anonimo del votante: el ID real de Telegram no se guarda en el repositorio."""
    return hmac.new(token.encode(), str(user_id).encode(), hashlib.sha256).hexdigest()[:12]


# --------------------------------------------------------------------------
# Texto para X (copiar y pegar a mano)
# --------------------------------------------------------------------------

X_LIMIT = 280  # caracteres por publicacion
X_URL_WEIGHT = 23  # X acorta cualquier enlace a 23


def x_weight(text: str) -> int:
    """Longitud tal como la cuenta X: casi todo vale 1, pero emojis y simbolos fuera del latin valen 2."""
    total = 0
    for c in text:
        o = ord(c)
        total += 1 if (o <= 0x10FF or 0x2000 <= o <= 0x200D or 0x2010 <= o <= 0x201F or 0x2032 <= o <= 0x2037) else 2
    return total


def x_price(value: float, gap: str = "") -> str:
    """39.99 -> '39,99€' ; 23.0 -> '23€' (con coma decimal, como en las publicaciones de X).
    Con gap=" " deja un espacio antes del euro: '39,99 €'."""
    text = f"{value:.2f}"
    return (text[:-3] if text.endswith(".00") else text.replace(".", ",")) + gap + "€"


def x_strike(text: str, mark: str = X_STRIKE_MARK) -> str:
    """Tacha las cifras (y la coma o el punto decimal) con un signo combinado: X no admite formato.

    El simbolo del euro NO se tacha: en X para ordenador el trazo del € se dibuja abajo, como un subrayado."""
    return "".join(c + mark if (c.isdigit() or c in ",.") else c for c in text)


def build_x_text(p: Product, url: str, ch: Channel, cat: dict | None = None) -> str:
    """Publicacion para X (hasta 280): titulo, PVPR tachado, precio actual, descuento y diferencia, y enlace.

    Deja una linea en blanco bajo el titulo para que puedas anadir a mano, tras comprobar el precio,
    el aviso de 'precio mas bajo'. Si x_hashtags / x_disclosure tienen texto, se anade al final.
    """
    lines = []
    gap = " " if ch.x_euro_space else ""
    if p.old_price and p.price and p.old_price > p.price:
        discount = p.discount or round(100 * (p.old_price - p.price) / p.old_price)
        old = x_price(p.old_price, gap)
        lines.append(f"❌ PVPR: {x_strike(old, ch.x_strike_mark) if ch.x_strike else old}")
        lines.append(f"🛒 Ahora: {x_price(p.price, gap)}")
        lines.append(f"−{discount} % · Diferencia {x_price(round(p.old_price - p.price, 2), gap)}")
    else:
        lines.append(f"🛒 Ahora: {x_price(p.price, gap)}")
    tail = " ".join(x for x in (ch.x_hashtags.strip(), f"({ch.x_disclosure.strip()})" if ch.x_disclosure.strip() else "") if x)
    rest = "\n\n" + "\n".join(lines) + "\n\n" + url + (f"\n{tail}" if tail else "")
    room = X_LIMIT - x_weight(rest.replace(url, "")) - X_URL_WEIGHT
    title = re.sub(r"\s+", " ", p.title).strip()
    if x_weight(title) > room:
        cut = title
        while cut and x_weight(cut) + 1 > room:
            cut = cut[:-1]
        cut = cut.rsplit(" ", 1)[0] if " " in cut and len(cut) > 20 else cut
        title = cut.rstrip(" ,.-–·:;(|") + "…"
    return title + rest


X_INTENT = "https://x.com/intent/post?text="
X_BUTTON_MAX = 2000  # Telegram rechaza las direcciones de boton demasiado largas


def x_intent_url(text: str) -> str | None:
    """Direccion que abre el compositor de X con el texto ya escrito; None si no cabe en un boton.

    X no deja adjuntar la foto por enlace: se guarda desde Telegram y se anade a mano.
    """
    url = X_INTENT + quote(text, safe="")
    return url if len(url) <= X_BUTTON_MAX else None


WA_SHARE = "https://wa.me/?text="


def wa_share_url(text: str) -> str | None:
    """Direccion que abre WhatsApp con el texto ya escrito (se elige el chat o el canal al enviarlo); None si no cabe
    en un boton. Sirve tanto en el movil como en WhatsApp Web."""
    url = WA_SHARE + quote(text, safe="")
    return url if len(url) <= X_BUTTON_MAX else None


def share_markup(x_link: str | None, wa_link: str | None, x_label: str) -> dict | None:
    """Fila de botones del mensaje privado: X (con el contador del dia) y WhatsApp, los que haya."""
    row = []
    if x_link:
        row.append({"text": x_label, "url": x_link})
    if wa_link:
        row.append({"text": "💬 WhatsApp", "url": wa_link})
    return {"inline_keyboard": [row]} if row else None


def maybe_send_x_copy(
    ch: Channel, state_path: Path, p: Product, cat: dict | None, tag: str | None,
    photo: bytes | None, photo_url: str | None, now: datetime, force: bool = False,
) -> bool:
    """Manda a tu chat privado la foto y el texto para X de esta oferta, si cumple descuento y cupo diario.

    Con `force` (ofertas que publicas tu a mano con un boton) se manda siempre: pediste esa oferta, asi que ni el
    descuento minimo ni el cupo diario la dejan sin su texto para X."""
    if not ch.x_copy:
        return False
    if p.discount < ch.x_min_discount and not force:
        return False
    token, alert_chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    if not token or not alert_chat:
        log.info("%s: sin %s definido; no se manda el texto para X", ch.name, ch.alert_chat_env)
        return False
    day = now.astimezone(ZoneInfo(ch.timezone)).date().isoformat()
    counter = _read_state_file(state_path).get("x_copy")
    sent_today = counter.get("n", 0) if isinstance(counter, dict) and counter.get("day") == day else 0
    if sent_today >= ch.x_max_per_day and not force:
        return False
    text = build_x_text(p, p.url or affiliate_url(p.asin, tag), ch, cat)
    link = x_intent_url(text) if ch.x_button else None
    count = f"{sent_today + 1}/{ch.x_max_per_day}"
    wa_link = wa_share_url(text) if ch.wa_button else None
    markup = share_markup(link, wa_link, f"𝕏 Abrir en X ({count} de hoy)")
    # Solo el texto: al copiar el mensaje entero (para X o para WhatsApp) no se cuela ninguna explicacion. El
    # contador del dia va en el boton.
    caption = f"<code>{escape(text)}</code>"
    if len(caption) > 1024:
        # No cabe en el pie de foto (tope 1024), sobre todo por los enlaces largos de AliExpress. Antes se
        # recortaba y el corte rompia la etiqueta <code>: Telegram lo rechazaba y no llegaba nada. Ahora la foto
        # va sola y el texto, entero, en un mensaje aparte (tope 4096).
        if photo is not None or photo_url:
            try:
                send_deal(token, alert_chat, f"📝 <b>Para X</b> ({count}): foto de la oferta, el texto va en el siguiente mensaje",
                          photo, photo_url)
            except TelegramError as exc:
                log.warning("%s: no se pudo enviar la foto para X (%s)", ch.name, exc)
        photo, photo_url = None, None
    try:
        try:
            send_deal(token, alert_chat, caption, photo, photo_url, markup)
        except TelegramError as exc:
            if not markup or exc.ambiguous:
                raise
            log.warning("%s: Telegram no acepto el boton de X (%s); se envia sin boton", ch.name, exc)
            send_deal(token, alert_chat, caption, photo, photo_url)
    except TelegramError as exc:
        log.warning("%s: no se pudo enviar el texto para X (%s)", ch.name, exc)
        return False
    set_state_key(state_path, "x_copy", {"day": day, "n": sent_today + 1})
    return True


# --------------------------------------------------------------------------
# Ofertas de reserva (publicacion manual con un boton)
# --------------------------------------------------------------------------


def _web_extra(p: Product) -> dict:
    """Datos que solo usa la web (precio anterior y foto): se guardan con cada publicacion."""
    out = {}
    if p.old_price and p.price and p.old_price > p.price:
        out["op"] = p.old_price
    if p.image:
        out["img"] = p.image
    return out


def product_to_dict(p: Product, cat: dict | None, now: datetime) -> dict:
    return {
        "a": p.asin, "title": p.title[:200], "p": p.price, "op": p.old_price, "r": p.rating,
        "n": p.reviews, "img": p.image, "c": (cat or {}).get("nombre", ""), "e": (cat or {}).get("emoji", ""),
        "t": now.isoformat(), **({"u": p.url, "st": p.store} if p.url else {}),
    }


def product_from_dict(d: dict) -> Product:
    return Product(
        asin=d["a"], title=d.get("title", ""), price=d.get("p"), old_price=d.get("op"),
        rating=d.get("r"), reviews=d.get("n"), image=d.get("img"), url=d.get("u", ""), store=d.get("st", ""),
    )


def diversify(items: list[dict], posted: dict, ch: Channel, now: datetime | None = None) -> list[dict]:
    """Deja en la reserva ofertas variadas: nada parecido a lo ya publicado ni entre si, una por categoria
    y nada del mismo tipo que lo publicado hace poco (otro protector de pantalla, de otro modelo)."""
    titles = [v.get("title", "") for v in posted.values()]
    kinds = [t for _, t in recent_kind_titles(posted, ch, now)]
    out, cats = [], set()
    for d in items:
        cat = d.get("c") or d["a"]
        title = d.get("title", "")
        if cat in cats or any(similar(title, t, ch.similarity) for t in titles):
            continue
        if any(same_kind(title, t) for t in kinds):
            continue
        cats.add(cat)
        titles.append(title)
        out.append(d)
    return out


def load_reserve(path: Path, now: datetime, ch: Channel, exclude: dict | None = None) -> list[dict]:
    """Ofertas de reserva todavia validas (recientes y no publicadas ni descartadas)."""
    raw = _read_state_file(path).get("reserve")
    if not isinstance(raw, list):
        return []
    cutoff = now - timedelta(hours=ch.reserve_hours)
    rejected = load_rejected(path, now)
    out, seen = [], set()
    for d in raw:
        if not isinstance(d, dict) or not isinstance(d.get("a"), str) or d["a"] in seen:
            continue
        if _ts(d) <= cutoff or d["a"] in (exclude or {}) or d["a"] in rejected:
            continue
        if not isinstance(d.get("p"), (int, float)):
            continue
        seen.add(d["a"])
        out.append(d)
    return diversify(out, exclude, ch, now) if exclude else out


def _offer_open(state_path: Path, now: datetime, ch: Channel) -> bool:
    """Hay una oferta de reserva a la que aun puedes contestar (Telegram guarda los toques 24 h)."""
    offer = _read_state_file(state_path).get("offer")
    return isinstance(offer, dict) and _ts(offer) > now - timedelta(hours=24)


def offer_keyboard(asin: str) -> dict:
    return {"inline_keyboard": [
        [{"text": "✅ Publicar en el canal", "callback_data": f"pub:{asin}"}],
        [{"text": "🗑 Descartar", "callback_data": f"skip:{asin}"}],
    ]}


def maybe_offer(ch: Channel, state_path: Path, now: datetime, tag: str | None) -> bool:
    """Tras varios fallos seguidos, te manda por privado una oferta de reserva con boton para publicarla."""
    if not ch.manual_offer:
        return False
    token, alert_chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    if not token or not alert_chat:
        return False
    if int(load_problem(state_path).get("fails", 0)) < ch.manual_after:
        return False
    pending = _read_state_file(state_path).get("offer")
    if isinstance(pending, dict) and now - _ts(pending) < timedelta(minutes=ch.manual_repeat_min):
        return False  # ya tienes una oferta esperando
    items = load_reserve(state_path, now, ch, exclude=load_state(state_path, ch.repeat_days, now))
    if not items:
        return False
    item = items[0]
    p = product_from_dict(item)
    cat = {"nombre": item["c"], "emoji": item.get("e", "")} if item.get("c") else None
    caption = (
        "⚠️ <b>Amazon no responde.</b> Oferta de reserva: abre el enlace y comprueba que el precio "
        "sigue igual antes de publicar.\n\n" + build_caption(p, affiliate_url(p.asin, tag), ch, cat)
    )
    markup = json.dumps(offer_keyboard(p.asin))
    msg_id = None
    try:
        if p.image and len(caption) <= 1000:
            try:
                body = tg_call("sendPhoto", token, {
                    "chat_id": alert_chat, "caption": caption, "parse_mode": "HTML",
                    "photo": full_size_image(p.image), "reply_markup": markup,
                }, retries=1)
            except TelegramError as exc:
                if exc.ambiguous:
                    raise
                body = None
        else:
            body = None
        if body is None:
            body = tg_call("sendMessage", token, {
                "chat_id": alert_chat, "text": caption, "parse_mode": "HTML", "reply_markup": markup,
            }, retries=1)
        msg_id = ((body or {}).get("result") or {}).get("message_id")
    except TelegramError as exc:
        log.warning("%s: no se pudo enviar la oferta de reserva (%s)", ch.name, exc)
        if not exc.ambiguous:
            return False
    set_state_key(state_path, "offer", {"a": p.asin, "m": msg_id, "t": now.isoformat()})
    log.info("%s: oferta de reserva %s enviada a tu chat privado", ch.name, p.asin)
    return True


def handle_offer_action(
    ch: Channel, state_path: Path, state: dict, action: str, asin: str, tag: str | None, now: datetime
) -> str:
    """Boton 'Publicar' o 'Descartar' de una oferta de reserva. Devuelve el texto de respuesta."""
    token, chat_id = get_secret(ch.token_env), get_secret(ch.chat_env)
    data = _read_state_file(state_path)
    reserve = load_reserve(state_path, now, ch)
    item = next((d for d in reserve if d["a"] == asin), None)
    pending = data.get("offer") if isinstance(data.get("offer"), dict) else {}
    offer_msg = pending.get("m") if pending.get("a") == asin else None

    def close(note_text: str) -> None:
        set_state_key(state_path, "reserve", [d for d in reserve if d["a"] != asin])
        if pending.get("a") == asin:
            set_state_key(state_path, "offer", None)
        alert_chat = get_secret(ch.alert_chat_env)
        if offer_msg and alert_chat and token:
            try:
                tg_call("editMessageReplyMarkup", token, {
                    "chat_id": alert_chat, "message_id": offer_msg,
                    "reply_markup": json.dumps({"inline_keyboard": []}),
                }, retries=0)
            except TelegramError:
                pass
        if token and alert_chat:
            try:
                tg_call("sendMessage", token, {"chat_id": alert_chat, "text": note_text}, retries=0)
            except TelegramError:
                pass

    if asin in state:
        close("Esa oferta ya estaba publicada en el canal.")
        return "Ya publicada"
    if action == "skip":
        rejected = load_rejected(state_path, now)
        rejected[asin] = {"t": now.isoformat(), "why": "descartada a mano"}
        set_state_key(state_path, "rejected", rejected)
        close("🗑 Oferta descartada: no se volverá a elegir.")
        return "Descartada"
    if item is None:
        close("Esa oferta ya ha caducado (pasaron más de %d h). Espera a la siguiente." % ch.reserve_hours)
        return "Oferta caducada"
    p = product_from_dict(item)
    cat = {"nombre": item["c"], "emoji": item.get("e", "")} if item.get("c") else None
    photo_url = full_size_image(p.image)
    photo = prepare_image(photo_url)
    try:
        msg_id = send_deal(
            token, chat_id, build_caption(p, affiliate_url(p.asin, tag), ch, cat),
            photo, photo_url, build_keyboard(ch, p.asin, tag),
        )
    except TelegramError as exc:
        if not exc.ambiguous:
            log.warning("%s: no se pudo publicar la oferta de reserva (%s)", ch.name, exc)
            return "No se pudo publicar"
        msg_id = None  # puede haber salido: se da por publicada para no repetirla
    state[asin] = {
        "t": now.isoformat(), "title": p.title[:200], "p": p.price, "d": p.discount,
        "c": item.get("c", ""), "e": item.get("e", ""), "m": msg_id, "v": [], "manual": True,
        **_web_extra(p),
    }
    next_post = now + timedelta(minutes=random.uniform(ch.interval_min, ch.interval_max))
    save_state(state_path, state, next_at=next_post, rejected=load_rejected(state_path, now), cats=load_cats(state_path))
    log.info("%s: publicada a mano la oferta de reserva %s", ch.name, asin)
    note(f"{ch.name}: publicada a mano {asin}")
    close(f"✅ Publicada en el canal: {p.title[:80]}")
    try:
        maybe_send_x_copy(ch, state_path, p, cat, tag, photo, photo_url, now, force=True)
    except Exception as err:
        log.warning("%s: texto para X: %s", ch.name, type(err).__name__)
    return "Publicada ✅"


def handle_review_action(ch: Channel, path: Path, cb: str, msg: dict, now: datetime) -> str:
    """Boton de la lista de revision (✅/❌/🚫). Devuelve el texto con el que se contesta al toque."""
    parsed = review.parse_callback(cb)
    if not parsed:
        return "Botón no válido"
    action, rid = parsed
    data = review.load(path)
    reply, also = review.apply(data, action, rid, now)
    review.save(path, data)
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    targets = [(rid, msg.get("message_id"))] + [(r, data["items"][r].get("m")) for r in also]
    for _, message_id in targets:  # se quitan los botones para que no se pulsen dos veces
        if token and chat and message_id:
            try:
                tg_call("editMessageReplyMarkup", token, {
                    "chat_id": chat, "message_id": message_id, "reply_markup": json.dumps({"inline_keyboard": []}),
                }, retries=0)
            except TelegramError:
                pass
    if also:
        reply += f" · {len(also)} más de la misma tienda"
    title = html.escape(str((data["items"].get(rid) or {}).get("title") or rid)[:60])
    if action == "ok":
        _tell(ch, f"✅ Aprobada: {title}\nSaldrá en uno de los huecos de tienda de hoy.")
    elif action == "shop":
        _tell(ch, f"🚫 Tienda descartada: {title}")
    else:
        _tell(ch, f"🗑️ Descartada: {title}")
    log.info("%s: revision %s %s -> %s", ch.name, action, rid, reply)
    note(f"{ch.name}: revision {action} {rid}")
    return reply


def send_reviews(ch: Channel, state_dir: Path, now: datetime) -> int:
    """Anota los candidatos de AliExpress y te manda por privado los que faltan por revisar. Devuelve cuantos envia."""
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    picks = _read_state_file(state_dir / aliexpress.PICKS_FILE).get("candidates")
    path = state_dir / review.FILE
    data = review.load(path)
    before = json.dumps(data, sort_keys=True)
    review.expire(data, now)
    if isinstance(picks, list):
        review.queue(data, [c for c in picks if isinstance(c, dict)], now)
    sent = 0
    if token and chat:
        for rid, item in review.to_send(data, now):
            text, markup = review.caption(item), json.dumps(review.keyboard(rid))
            msg_id = None
            try:
                body = None
                if item.get("image") and len(text) <= 1000:
                    try:
                        body = tg_call("sendPhoto", token, {
                            "chat_id": chat, "caption": text, "parse_mode": "HTML",
                            "photo": item["image"], "reply_markup": markup}, retries=1)
                    except TelegramError as exc:
                        if exc.ambiguous:
                            raise
                if body is None:
                    body = tg_call("sendMessage", token, {
                        "chat_id": chat, "text": text, "parse_mode": "HTML", "reply_markup": markup}, retries=1)
                msg_id = ((body or {}).get("result") or {}).get("message_id")
            except TelegramError as exc:
                log.warning("%s: no se pudo enviar la revision de %s (%s)", ch.name, rid, exc)
                if not exc.ambiguous:
                    break  # Telegram falla: se reintenta en la siguiente ejecucion
            review.mark_sent(data, rid, msg_id, now)
            sent += 1
    if json.dumps(data, sort_keys=True) != before:
        review.save(path, data)
    if sent:
        log.info("%s: %d productos de AliExpress enviados a tu chat para revisar", ch.name, sent)
    return sent


# --------------------------------------------------------------------------
# Publicacion a mano: le mandas al bot un enlace de Amazon por privado
# --------------------------------------------------------------------------

MANUAL_HOURS = 6         # una vista previa sin contestar caduca (el precio puede haber cambiado)
MANUAL_PER_TICK = 3      # enlaces atendidos por ejecucion, como mucho
ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{10})(?=[/?#&]|$)", re.I)
BARE_ASIN_RE = re.compile(r"(?<![A-Z0-9])(B0[A-Z0-9]{8})(?![A-Z0-9])")
SHORT_LINK_RE = re.compile(r"https?://(?:www\.)?(?:amzn\.(?:eu|to)|a\.co)/\S+", re.I)
MANUAL_MAX_LINKS = 15    # enlaces que se aceptan en un solo mensaje
MANUAL_TODO_HOURS = 1    # un enlace pendiente de atender caduca pasado este tiempo
MANUAL_HELP = ("Mándame un enlace de Amazon.es (también vale el corto amzn.eu o un ASIN B0…), de PowerPlanet "
               "o de AliExpress y te devuelvo una vista previa con el botón para publicarlo en el canal.")
OLD_PRICE_SELECTORS = (
    "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
    "#corePriceDisplay_desktop_feature_div .a-text-price .a-offscreen",
    "#corePrice_feature_div .a-text-price .a-offscreen",
    "#corePrice_desktop .a-text-price .a-offscreen",
    ".basisPrice .a-offscreen",
)


def asin_in_text(text: str, session: requests.Session | None = None) -> str | None:
    """ASIN de un enlace de Amazon o escrito suelto. Los enlaces cortos (amzn.eu) se siguen hasta la ficha."""
    m = ASIN_RE.search(text or "")
    if m:
        return m.group(1).upper()
    m = BARE_ASIN_RE.search((text or "").upper())
    if m:
        return m.group(1)
    m = SHORT_LINK_RE.search(text or "")
    if m and session is not None:
        try:
            r = session.get(m.group(0), timeout=20, allow_redirects=True)
        except requests.RequestException:
            return None
        m2 = ASIN_RE.search(getattr(r, "url", "") or "")
        return m2.group(1).upper() if m2 else None
    return None


def parse_listing(html: str, asin: str) -> Product | None:
    """Producto a partir de su ficha (titulo, precio, PVPR, valoracion, foto), o None si falta titulo o precio."""
    soup = BeautifulSoup(html, "html.parser")
    title = _text(soup.select_one("#productTitle"))
    price, available = crossamz.page_price(html)
    if not title or not price or not available:
        return None
    old = None
    for sel in OLD_PRICE_SELECTORS:
        value = parse_price(_text(soup.select_one(sel)))
        if value and value > price:
            old = value
            break
    rating_el = soup.select_one("#acrPopover")
    rating = parse_rating(rating_el.get("title") if rating_el and rating_el.get("title") else
                          _text(soup.select_one("#averageCustomerReviews span.a-icon-alt")))
    reviews = parse_count(_text(soup.select_one("#acrCustomerReviewText")))
    img = soup.select_one("#landingImage") or soup.select_one("#imgBlkFront")
    image = None
    if img is not None:
        image = img.get("data-old-hires") or None
        if not image and img.get("data-a-dynamic-image"):
            try:
                image = next(iter(json.loads(img["data-a-dynamic-image"])), None)
            except ValueError:
                image = None
        image = image or img.get("src")
    return Product(asin=asin, title=title, price=price, old_price=old, rating=rating, reviews=reviews, image=image)


def manual_links(text: str) -> list[str]:
    """Los enlaces (o ASIN sueltos) de un mensaje, uno por elemento y sin repetir. Vacio si no hay ninguno."""
    out: list[str] = []
    for tok in re.split(r"\s+", (text or "").strip()):
        tok = tok.strip("<>()[]\"',;")
        if tok and (tok.lower().startswith(("http://", "https://")) or BARE_ASIN_RE.fullmatch(tok)) and tok not in out:
            out.append(tok)
    return out[:MANUAL_MAX_LINKS]


def manual_keyboard(asin: str) -> dict:
    return {"inline_keyboard": [
        [{"text": "✅ Publicar en el canal", "callback_data": f"mpub:{asin}"}],
        [{"text": "❌ Descartar", "callback_data": f"mno:{asin}"}],
    ]}


def _manual_items(state_path: Path, now: datetime) -> dict:
    raw = _read_state_file(state_path).get("manual")
    if not isinstance(raw, dict):
        return {}
    cutoff = now - timedelta(hours=MANUAL_HOURS)
    return {a: d for a, d in raw.items() if isinstance(d, dict) and _ts(d) > cutoff}


def _manual_todo(state_path: Path, now: datetime) -> list[dict]:
    """Enlaces recibidos que aun no se han atendido (un maximo de MANUAL_PER_TICK por ejecucion)."""
    raw = _read_state_file(state_path).get("manual_todo")
    if not isinstance(raw, list):
        return []
    cutoff = now - timedelta(hours=MANUAL_TODO_HOURS)
    out = []
    for d in raw:
        try:
            if isinstance(d, dict) and d.get("text") and datetime.fromisoformat(d["t"]) > cutoff:
                out.append(d)
        except (KeyError, ValueError, TypeError):
            continue
    return out


def _tell(ch: Channel, text: str) -> None:
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    if token and chat:
        try:
            tg_call("sendMessage", token, {"chat_id": chat, "text": text, "parse_mode": "HTML"}, retries=0)
        except TelegramError:
            pass


def handle_manual_request(ch: Channel, state_path: Path, state: dict, text: str, tag: str | None,
                          now: datetime, session: requests.Session) -> str:
    """Un mensaje tuyo con un enlace: te manda la vista previa con botones. Devuelve una frase para el log."""
    stripped = (text or "").strip()
    store, link = manual.detect(stripped)
    if store:
        found = other_store_product(ch, state_path, store, link, now, session)
        if isinstance(found, str):
            _tell(ch, found)
            return f"{store}: {found[:60]}"
        p, info = found
        return send_preview(ch, state_path, state, p, info, tag, now)
    asin = asin_in_text(stripped, session)
    if not asin:
        _tell(ch, MANUAL_HELP if stripped.startswith("/") or not stripped
              else "No encuentro ningún producto de Amazon en ese mensaje. " + MANUAL_HELP)
        return "sin ASIN"
    try:
        html = amazon_getter(session, ch)(f"{BASE}/dp/{asin}")
    except (Blocked, LocationError) as exc:
        _tell(ch, f"Amazon no responde ahora mismo ({escape(str(exc))}). Vuelve a mandarme {asin} en unos minutos.")
        return f"{asin}: Amazon no responde"
    p = parse_listing(html, asin)
    if p is None:
        _tell(ch, f"No he podido leer el título o el precio de {asin} (puede que no esté disponible o no tenga "
                  "vendedor destacado).")
        return f"{asin}: ficha sin precio"
    return send_preview(ch, state_path, state, p, [], tag, now)


def own_history_line(state_dir: Path, p: Product, ch: Channel, now: datetime) -> str:
    """Contraste rapido con lo que el bot ha visto del producto en Amazon (minimo y mediana de 30 dias)."""
    try:
        hist = pricehist.load(state_dir / "precios_amazon.json")
        ref = pricehist.reference(hist.get("p", {}).get(p.asin), now.astimezone(ZoneInfo(ch.timezone)).date())
    except Exception:
        return ""
    if not ref:
        return "📈 Aún no tengo historial propio suficiente de este producto."
    line = f"📈 Historial propio ({ref['span']} días): mínimo {fmt_eur(ref['low30'])}, mediana {fmt_eur(ref['median'])}"
    if p.price and p.price <= ref["low30"] * 1.005:
        line += " · 🔥 es el precio más bajo que he visto"
    elif p.price and p.price > ref["median"]:
        line += " · ⚠️ por encima de la mediana"
    return line


def send_preview(ch: Channel, state_path: Path, state: dict, p: Product, info: list[str], tag: str | None,
                 now: datetime) -> str:
    """Te manda por privado el mensaje tal y como saldria, con avisos arriba y los botones Publicar/Descartar."""
    key = p.asin
    if not p.store:
        line = own_history_line(state_path.parent, p, ch, now)
        if line:
            info = [*info, line]
    warn = "".join(f"\n{escape(line)}" for line in info)
    if key in state:
        when = _ts(state[key]).astimezone(ZoneInfo(ch.timezone)).strftime("%d/%m %H:%M")
        warn += f"\n⚠️ Ya se publicó el {when}."
    if not p.discount:
        warn += "\nℹ️ No hay precio anterior: saldrá sin descuento."
    caption = f"👀 <b>Vista previa</b>{warn}\n\n" + build_caption(p, affiliate_url(p.asin, tag), ch)
    if len(caption) > 1024:  # pie de foto de Telegram: se recortan los avisos, nunca el mensaje
        caption = "👀 <b>Vista previa</b>\n\n" + build_caption(p, affiliate_url(p.asin, tag), ch)
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    photo_url = full_size_image(p.image) if not p.store else p.image
    try:
        msg_id = send_deal(token, chat, caption, None, photo_url, manual_keyboard(key))
    except TelegramError as exc:
        log.warning("%s: no se pudo enviar la vista previa de %s (%s)", ch.name, key, exc)
        return f"{key}: vista previa no enviada"
    items = _manual_items(state_path, now)
    items[key] = {**product_to_dict(p, None, now), "m": msg_id}
    set_state_key(state_path, "manual", items)
    return f"{key}: vista previa enviada ({fmt_eur(p.price)}, -{p.discount}%)"


PAGE_HEADERS = {"User-Agent": HEADER_PROFILES[0]["User-Agent"], "Accept": _ACCEPT_HTML,
                "Accept-Language": "es-ES,es;q=0.9"}


def other_store_product(ch: Channel, state_path: Path, store: str, link: str, now: datetime,
                        session: requests.Session) -> tuple[Product, list[str]] | str:
    """(producto, avisos) de un enlace de PowerPlanet o AliExpress, o un texto con el motivo si no se puede."""
    try:
        local = now.astimezone(ZoneInfo(ch.timezone))
    except ZoneInfoNotFoundError:
        local = now
    if store == "powerplanet":
        url = get_secret(feed.FEED_ENV)
        if not url:
            return "Falta el secreto AWIN_FEED_URL: no puedo buscar el producto en el feed de PowerPlanet."
        page: dict = {}
        try:
            r = requests.get(link, timeout=20, headers=PAGE_HEADERS)
            if r.status_code == 200:
                page = manual.parse_pp_page(r.text)
        except requests.RequestException:
            pass
        try:
            rows = [r for r in feed.read_rows(feed.download(url, attempts=2)) if feed.row_usable(r)]
        except Exception as exc:  # sin detalles: el error podria llevar la URL con la clave
            return f"No he podido descargar el feed de PowerPlanet ({type(exc).__name__}). Prueba en unos minutos."
        hist = feed.load_history(state_path.parent / "feed_powerplanet.json")
        found, info = manual.pp_item(rows, link, page, None, local.date())
        if found is None:
            return info[0]
        entry = hist.get("p", {}).get(found["key"][3:])
        line = manual.pp_history_line(entry, local.date())
        if line:
            info.insert(1, "📈 " + line[0].upper() + line[1:])
    else:
        creds = tuple((get_secret(n) or "").strip()
                      for n in (aliexpress.ENV_KEY, aliexpress.ENV_SECRET, aliexpress.ENV_TRACKING))
        if not all(creds):
            return "Faltan los secretos de AliExpress: no puedo consultar el producto."
        for value in creds[:2]:
            register_secret(value)
        pid = manual.ae_id(link)
        if pid is None and manual.is_ae_short(link):
            try:
                r = session.get(link, timeout=20, allow_redirects=True)
                pid = manual.ae_id(getattr(r, "url", "") or "")
            except requests.RequestException:
                pid = None
        if pid is None:
            return "No encuentro el número de producto en ese enlace de AliExpress."
        key, secret, tracking = creds
        params = {"product_ids": pid, "country": "ES", "target_currency": "EUR", "target_language": "ES",
                  "tracking_id": tracking}
        try:
            products = aliexpress.find_products(aliexpress.call(aliexpress.DETAIL_METHOD, params, key, secret))
        except Exception as exc:
            return f"La API de AliExpress no ha respondido ({type(exc).__name__}). Prueba en unos minutos."
        api_item = next((x for x in map(aliexpress.item_from, products) if x), None)
        if api_item is None:
            return f"AliExpress no devuelve el producto {pid} (puede que no esté en el programa de afiliados)."
        rv = review.load(state_path.parent / review.FILE)
        found, info = manual.ae_item(api_item, rv.get("trusted", {}), rv.get("blocked", {}))
        before = found["url"]
        found["url"] = _ae_short(ch, found["key"], pid, before, key, secret, tracking)
        if found["url"] != before:
            info.append(f"🔗 Enlace corto: {found['url']}")
        elif len(before) > aliexpress.SHORT_LINK_MAX:
            info.append(f"🔗 Sin enlace corto: se usa el largo ({len(before)} caracteres)")
        if "s.click.aliexpress.com" not in found["url"]:
            info.append("⚠️ La API no ha dado enlace de afiliado: revisa el enlace antes de publicar.")
    p = Product(asin=found["key"], title=found["title"], price=found["price"], old_price=found["old"],
                rating=found["rating"], reviews=found["reviews"], image=found["image"], url=found["url"],
                store=found["store"])
    return p, info


def handle_manual_action(ch: Channel, state_path: Path, state: dict, action: str, asin: str, tag: str | None,
                         now: datetime, msg: dict) -> str:
    """Boton de la vista previa: 'mpub' publica en el canal, 'mno' la descarta. Devuelve la respuesta al toque."""
    token, chat_id, alert_chat = get_secret(ch.token_env), get_secret(ch.chat_env), get_secret(ch.alert_chat_env)
    items = _manual_items(state_path, now)
    item = items.pop(asin, None)
    set_state_key(state_path, "manual", items)
    if token and alert_chat and msg.get("message_id"):  # fuera botones, para no pulsar dos veces
        try:
            tg_call("editMessageReplyMarkup", token, {"chat_id": alert_chat, "message_id": msg["message_id"],
                                                      "reply_markup": json.dumps({"inline_keyboard": []})}, retries=0)
        except TelegramError:
            pass
    if item is None:
        _tell(ch, f"La vista previa de {asin} ha caducado (más de {MANUAL_HOURS} h). Vuelve a mandarme el enlace.")
        return "Caducada"
    if action == "mno":
        _tell(ch, f"🗑️ Descartada: {html.escape(str(item.get('title') or asin)[:60])}")
        return "Descartada"
    if ch.manual_queue:
        queue = _manual_queue(state_path)
        if any(d.get("a") == asin for d in queue):
            return "Ya estaba en cola"
        queue.append({**item, "q": now.isoformat()})
        set_state_key(state_path, "manual_queue", queue)
        eta = queue_eta(ch, state_path, now, len(queue))
        log.info("%s: %s en cola (nº %d)", ch.name, asin, len(queue))
        # el aviso emergente del boton solo se ve si se contesta al momento; el bot lee los toques cada tick, asi que la
        # confirmacion de verdad es este mensaje
        _tell(ch, f"✅ En cola nº {len(queue)}: {html.escape(str(item.get('title') or asin)[:60])}\n{eta}")
        return f"En cola ✅ nº {len(queue)} · {eta}"
    p = product_from_dict(item)
    if not _post_manual(ch, state_path, state, p, tag, now, token, chat_id):
        log.warning("%s: no se pudo publicar %s a mano", ch.name, asin)
        items[asin] = item  # se deja para reintentar con otra vista previa
        set_state_key(state_path, "manual", items)
        _tell(ch, f"Telegram no dejó publicar {asin}. Vuelve a mandarme el enlace para reintentarlo.")
        return "No se pudo publicar"
    return "Publicada ✅"


def _post_manual(ch: Channel, state_path: Path, state: dict, p: Product, tag: str | None, now: datetime,
                 token: str | None, chat_id: str | None) -> bool:
    """Publica en el canal un producto que has aprobado a mano y manda su texto para X. False = Telegram lo rechazo."""
    asin = p.asin
    photo_url = full_size_image(p.image)
    photo = prepare_image(photo_url)
    try:
        msg_id = send_deal(token, chat_id, build_caption(p, affiliate_url(p.asin, tag), ch), photo, photo_url,
                           build_keyboard(ch, p.asin, tag, url=p.url or None, store=p.store or None))
    except TelegramError as exc:
        if not exc.ambiguous:
            log.warning("%s: no se pudo publicar %s a mano (%s)", ch.name, asin, exc)
            return False
        msg_id = None
    state[asin] = {"t": now.isoformat(), "title": p.title[:200], "p": p.price, "d": p.discount, "c": "", "e": "",
                   "m": msg_id, "v": [], "manual": True, **_web_extra(p)}
    if p.url:
        state[asin].update(u=p.url, st=p.store)
    next_post = now + timedelta(minutes=random.uniform(ch.interval_min, ch.interval_max))
    save_state(state_path, state, next_at=next_post, rejected=load_rejected(state_path, now), cats=load_cats(state_path))
    log.info("%s: publicada a mano %s", ch.name, asin)
    note(f"{ch.name}: publicada a mano {asin}")
    try:
        maybe_send_x_copy(ch, state_path, p, None, tag, photo, photo_url, now, force=True)
    except Exception as err:
        log.warning("%s: texto para X: %s", ch.name, type(err).__name__)
    return True


QUEUE_TRIES = 3  # intentos de publicar una oferta en cola antes de descartarla


def _manual_queue(state_path: Path) -> list[dict]:
    raw = _read_state_file(state_path).get("manual_queue")
    return [d for d in raw if isinstance(d, dict) and d.get("a")] if isinstance(raw, list) else []


def queue_eta(ch: Channel, state_path: Path, now: datetime, position: int) -> str:
    """'saldra hacia las 11:35' (hueco siguiente + un intervalo por cada oferta que va delante)."""
    tz = ZoneInfo(ch.timezone)
    nxt = load_next_at(state_path)
    when = max(nxt, now) if nxt else now
    when += timedelta(minutes=(position - 1) * (ch.interval_min + ch.interval_max) / 2)
    local = when.astimezone(tz)
    minutes = local.hour * 60 + local.minute
    if minutes >= hhmm(ch.window_end):
        return "saldrá mañana a primera hora"
    if minutes < hhmm(ch.window_start):
        return f"saldrá hacia las {ch.window_start}"
    return f"saldrá hacia las {local.strftime('%H:%M')}"


def publish_queued(ch: Channel, state_path: Path, state: dict, tag: str | None, now: datetime,
                   token: str, chat_id: str, session: requests.Session | None = None) -> bool:
    """Publica la primera oferta de la cola (la que aprobaste a mano) si toca. True = se ha publicado una.

    Una oferta de Amazon se vuelve a mirar antes: si ya no esta disponible o su precio ha subido mas de un 3 %, se
    descarta y se te avisa; si Amazon no responde, se deja en la cola para el siguiente intento."""
    queue = _manual_queue(state_path)
    if not queue:
        return False
    cutoff = now - timedelta(hours=ch.manual_queue_hours)
    keep = []
    for d in queue:
        try:
            alive = datetime.fromisoformat(d["q"]) > cutoff
        except (KeyError, ValueError, TypeError):
            alive = False
        if alive:
            keep.append(d)
        else:
            _tell(ch, f"⏭️ Caducó en la cola (más de {ch.manual_queue_hours} h): {escape(str(d.get('title', d.get('a'))))[:90]}")
    queue = keep
    while queue:
        item = queue[0]
        p = product_from_dict(item)
        why = ""
        if not p.store:
            session = session or make_session()
            try:
                html = amazon_getter(session, ch)(f"{BASE}/dp/{p.asin}")
            except (Blocked, LocationError) as exc:
                log.info("%s: %s en cola, Amazon no responde (%s); se reintenta", ch.name, p.asin, exc)
                set_state_key(state_path, "manual_queue", queue)
                return False
            fresh = parse_listing(html, p.asin)
            if fresh is None:
                why = "ya no está disponible o no tiene precio"
            elif fresh.price and p.price and fresh.price > p.price * 1.03:
                why = f"el precio ha subido ({fmt_eur(fresh.price)} frente a {fmt_eur(p.price)})"
            elif fresh.price:
                p = replace(p, price=fresh.price, old_price=fresh.old_price or p.old_price)
        if why:
            queue.pop(0)
            _tell(ch, f"⏭️ Descartada de la cola, {why}: {escape(p.title)[:90]}")
            continue
        if _post_manual(ch, state_path, state, p, tag, now, token, chat_id):
            queue.pop(0)
            set_state_key(state_path, "manual_queue", queue)
            return True
        item["tries"] = int(item.get("tries", 0)) + 1
        if item["tries"] >= QUEUE_TRIES:
            queue.pop(0)
            _tell(ch, f"⏭️ Descartada de la cola, Telegram la rechazó {QUEUE_TRIES} veces: {escape(p.title)[:90]}")
            continue
        break
    set_state_key(state_path, "manual_queue", queue)
    return False


# --------------------------------------------------------------------------
# Ofertas de tienda (PowerPlanet y AliExpress) entre las de Amazon
# --------------------------------------------------------------------------

STORE_SKIP_HOURS = 24  # un candidato que no paso la comprobacion previa no se vuelve a probar hasta pasado esto


def store_active(ch: Channel, now: datetime) -> bool:
    if not ch.store_start or not any(ch.store_daily.values()):
        return False
    try:
        local = now.astimezone(ZoneInfo(ch.timezone)).date()
        return local >= date.fromisoformat(ch.store_start)
    except (ValueError, ZoneInfoNotFoundError):
        return False


def _check_powerplanet(cand: dict, ch: Channel, today: date) -> tuple[dict | None, str]:
    """Comprobacion previa en la ficha de la web (no en el enlace de afiliado: asi no hay clics falsos).
    Devuelve (candidato con el precio de la ficha, '') o (None, motivo). Sin ficha o sin respuesta se acepta el feed."""
    page_url = cand.get("page") or ""
    if not page_url:
        log.info("%s: %s sin direccion de ficha en el feed; se publica con el precio del feed", ch.name, cand["key"])
        return cand, ""
    try:
        r = requests.get(page_url, timeout=20, headers=PAGE_HEADERS)
    except requests.RequestException as exc:
        log.info("%s: %s la ficha no responde (%s); se publica con el precio del feed", ch.name, cand["key"],
                 type(exc).__name__)
        return cand, ""
    if r.status_code in (404, 410):
        return None, "la ficha ya no existe"
    if r.status_code != 200:
        log.info("%s: %s ficha con HTTP %s; se publica con el precio del feed", ch.name, cand["key"], r.status_code)
        return cand, ""
    if storeposts.page_sold_out(r.text):
        return None, "agotado en la ficha"
    page = manual.parse_pp_page(r.text)
    out = dict(cand)
    price = page.get("price")
    if price:
        if price > cand["price"] * 1.02:
            return None, f"el precio de la ficha ({price:.2f}) es mayor que el del feed ({cand['price']:.2f})"
        out["price"] = round(price, 2)
    days = storeposts.delivery_days(page.get("delivery", ""), today)
    if days is not None and days > ch.store_max_delivery_days:
        return None, f"entrega en {days} dias (tope {ch.store_max_delivery_days})"
    return out, ""


def _ae_short(ch: Channel, key_name: str, pid: str, url: str, key: str, secret: str, tracking: str) -> str:
    """El enlace corto de afiliado si la API lo da (cabe en el boton de X y queda limpio); si no, el que habia."""
    try:
        short, why = aliexpress.short_link(pid, key, secret, tracking)
    except Exception as exc:  # nunca impide publicar
        short, why = None, type(exc).__name__
    if short and len(short) < len(url or "x" * 9999):
        log.info("%s: %s enlace corto de AliExpress: %s (antes %d caracteres)", ch.name, key_name, short, len(url))
        return short
    log.info("%s: %s sin enlace corto de AliExpress: %s", ch.name, key_name, why)
    return url


def _check_aliexpress(cand: dict, ch: Channel) -> tuple[dict | None, str]:
    """Vuelve a pedir el producto a la API: sigue existiendo y su precio no ha subido mas de un 5 %.
    Motivo "api" = no se pudo comprobar (no se apunta como descartado)."""
    creds = tuple((get_secret(n) or "").strip()
                  for n in (aliexpress.ENV_KEY, aliexpress.ENV_SECRET, aliexpress.ENV_TRACKING))
    if not all(creds):
        return None, "api"
    for value in creds[:2]:
        register_secret(value)
    key, secret, tracking = creds
    params = {"product_ids": cand["id"], "country": "ES", "target_currency": "EUR", "target_language": "ES",
              "tracking_id": tracking}
    try:
        products = aliexpress.find_products(aliexpress.call(aliexpress.DETAIL_METHOD, params, key, secret))
    except Exception as exc:
        log.info("%s: %s la API de AliExpress no responde (%s)", ch.name, cand["key"], type(exc).__name__)
        return None, "api"
    api = next((x for x in map(aliexpress.item_from, products) if x), None)
    if api is None:
        return None, "ya no esta en la API de AliExpress"
    if api["price"] > cand["price"] * 1.05:
        return None, f"el precio ha subido ({api['price']:.2f} frente a {cand['price']:.2f})"
    out = dict(cand)
    out["price"] = api["price"]
    if api.get("link"):
        out["url"] = api["link"]
    out["url"] = _ae_short(ch, cand["key"], cand["id"], out.get("url", ""), key, secret, tracking)
    if api.get("image") and not out.get("image"):
        out["image"] = api["image"]
    return out, ""


def publish_store_offer(ch: Channel, state_path: Path, state: dict, state_dir: Path, tag: str | None,
                        now: datetime, token: str, chat_id: str, rng=None) -> bool:
    """Si esta franja toca una oferta de tienda, la comprueba y la publica. True = se ha publicado una."""
    if not store_active(ch, now):
        return False
    tz = ZoneInfo(ch.timezone)
    local = now.astimezone(tz)
    counts = storeposts.counts_today(state, local.date(), tz)
    left = storeposts.remaining(ch.store_daily, counts)
    if not left:
        return False
    minutes_left = max(0.0, hhmm(ch.window_end) - (local.hour * 60 + local.minute))
    avg = (ch.interval_min + ch.interval_max) / 2
    if not storeposts.draw(sum(left.values()), minutes_left, avg, rng or random.random):
        return False
    skip = {k: v for k, v in (_read_state_file(state_path).get("store_skip") or {}).items()
            if isinstance(v, str) and (storeposts._age_days(v, now) or 0) < STORE_SKIP_HOURS / 24}
    pools = {
        "powerplanet": storeposts.pp_candidates(_read_state_file(state_dir / feed.PICKS_FILE),
                                                _read_state_file(state_dir / crossamz.FILE), state, now),
        "aliexpress": storeposts.ae_candidates(review.load(state_dir / review.FILE), state, now),
    }
    recent = recent_kind_titles(state, ch, now)
    for store in storeposts.store_order(left, ch.store_daily, counts):
        tries = 0
        for cand in pools.get(store, []):
            if tries >= storeposts.MAX_TRIES:
                break
            if cand["key"] in skip or any(same_kind(cand["title"], t) for _, t in recent):
                continue
            tries += 1
            if store == "powerplanet":
                checked, why = _check_powerplanet(cand, ch, local.date())
            else:
                checked, why = _check_aliexpress(cand, ch)
            if checked is None:
                log.info("%s: %s no pasa la comprobacion previa (%s)", ch.name, cand["key"], why)
                if why != "api":
                    skip[cand["key"]] = now.isoformat()
                    set_state_key(state_path, "store_skip", skip)
                continue
            if _publish_store_candidate(ch, state_path, state, state_dir, tag, now, token, chat_id, checked):
                return True
    return False


def _publish_store_candidate(ch: Channel, state_path: Path, state: dict, state_dir: Path, tag: str | None,
                             now: datetime, token: str, chat_id: str, cand: dict) -> bool:
    label = storeposts.LABELS[cand["store"]]
    p = Product(asin=cand["key"], title=cand["title"], price=cand["price"],
                old_price=cand["old"] if cand.get("old") and cand["old"] > cand["price"] else None,
                rating=cand.get("rating"), reviews=cand.get("reviews"), image=cand.get("image") or None,
                url=cand["url"], store=label)
    photo_url = full_size_image(p.image)
    photo = prepare_image(photo_url)
    try:
        msg_id = send_deal(token, chat_id, build_caption(p, affiliate_url(p.asin, tag), ch), photo, photo_url,
                           build_keyboard(ch, p.asin, tag, url=p.url or None, store=p.store or None))
    except TelegramError as exc:
        if not exc.ambiguous:
            log.warning("%s: no se pudo publicar %s (%s)", ch.name, p.asin, exc)
            return False
        log.warning("%s: envio sin confirmar (%s); se da por publicado para no repetirlo", ch.name, exc)
        msg_id = None
    state[p.asin] = {"t": now.isoformat(), "title": p.title[:200], "p": p.price, "d": p.discount, "c": "", "e": "",
                     "m": msg_id, "v": [], "u": p.url, "st": label, "auto": True, **_web_extra(p)}
    next_post = now + timedelta(minutes=random.uniform(ch.interval_min, ch.interval_max))
    save_state(state_path, state, next_at=next_post, rejected=load_rejected(state_path, now), cats=load_cats(state_path))
    if cand["store"] == "aliexpress" and cand.get("rid"):
        try:
            rv = review.load(state_dir / review.FILE)
            review.mark_published(rv, cand["rid"])
            review.save(state_dir / review.FILE, rv)
        except OSError as exc:
            log.warning("%s: no se pudo marcar %s como publicado (%s)", ch.name, p.asin, type(exc).__name__)
    log.info("%s: publicada oferta de tienda %s (%s, -%d%%)", ch.name, p.asin, label, p.discount)
    note(f"{ch.name}: publicada {p.asin} ({label}, -{p.discount}%)")
    try:
        maybe_send_x_copy(ch, state_path, p, None, tag, photo, photo_url, now)
    except Exception as err:
        log.warning("%s: texto para X: %s", ch.name, type(err).__name__)
    return True


def telegram_pending(ch: Channel, token: str) -> int:
    """Avisos que Telegram dice tener pendientes de entregar (0 si no lo dice). Se registra para diagnosticar."""
    try:
        info = (tg_call("getWebhookInfo", token, {}, retries=0) or {}).get("result")
    except TelegramError as exc:
        log.info("%s: telegram: no se pudo consultar getWebhookInfo (%s)", ch.name, exc)
        return 0
    if not isinstance(info, dict):
        return 0
    pending = info.get("pending_update_count")
    pending = pending if isinstance(pending, int) else 0
    log.info("%s: telegram: pendientes segun Telegram %d%s%s", ch.name, pending,
             " (hay un webhook configurado)" if info.get("url") else "",
             f" (ultimo error: {scrub(str(info['last_error_message']))})" if info.get("last_error_message") else "")
    return pending


def process_votes(
    ch: Channel, state_path: Path, state: dict, tag: str | None, now: datetime | None = None,
    poll_timeout: int = 0,
) -> int:
    """Lee los toques en 👍 pendientes, actualiza los contadores y los botones. Devuelve cuantos mensajes cambiaron."""
    token, chat_id = get_secret(ch.token_env), get_secret(ch.chat_env)
    if not token or not chat_id:
        return 0
    now = now or datetime.now(timezone.utc)
    alert_chat = get_secret(ch.alert_chat_env) if ch.manual_offer else None
    raw_offset = _read_state_file(state_path).get("tg_offset")
    offset = raw_offset if isinstance(raw_offset, int) else None
    changed: set[str] = set()
    new_offset = offset
    manual_chat = get_secret(ch.alert_chat_env) if ch.name == REVIEW_CHANNEL else None
    requests_in: list[str] = []
    n_updates = n_messages = n_buttons = 0
    checked = poll_timeout > 0  # esperando a proposito: no hace falta preguntar que hay pendiente
    for _ in range(6):  # 100 avisos por llamada
        data = {"timeout": poll_timeout, "limit": 100, "allowed_updates": json.dumps(["callback_query", "message"])}
        if new_offset is not None:
            data["offset"] = new_offset
        try:
            updates = (tg_call("getUpdates", token, data, retries=1) or {}).get("result") or []
        except TelegramError as exc:
            log.warning("%s: no se pudieron leer los votos (%s)", ch.name, exc)
            break
        if not updates:
            if not n_updates and not checked:
                # ¿tiene Telegram algo pendiente que no nos ha dado? Si es asi, se espera unos segundos a que lo entregue
                checked = True
                if telegram_pending(ch, token):
                    poll_timeout = 5
                    continue
            break
        for up in updates:
            n_updates += 1
            n_messages += isinstance(up.get("message"), dict)
            n_buttons += isinstance(up.get("callback_query"), dict)
            new_offset = max(new_offset or 0, int(up.get("update_id", 0)) + 1)
            message = up.get("message")
            if isinstance(message, dict):  # solo se atiende lo que le escribes tu por privado
                if manual_chat and str((message.get("chat") or {}).get("id")) == str(manual_chat):
                    requests_in.append(message.get("text") or message.get("caption") or "")
                continue
            cq = up.get("callback_query") or {}
            msg = cq.get("message") or {}
            chat = msg.get("chat") or {}
            same_chat = str(chat.get("id")) == str(chat_id) or (
                chat.get("username") and f"@{chat['username']}".lower() == str(chat_id).lower()
            )
            cb = cq.get("data") or ""
            if manual_chat and str(chat.get("id")) == str(manual_chat) and (cb.startswith("mpub:") or cb.startswith("mno:")):
                action, _, manual_asin = cb.partition(":")
                reply = handle_manual_action(ch, state_path, state, action, manual_asin, tag, now, msg)
                try:
                    tg_call("answerCallbackQuery", token, {"callback_query_id": cq.get("id"), "text": reply}, retries=0)
                except TelegramError:
                    pass
                continue
            review_chat = get_secret(ch.alert_chat_env)
            if review_chat and str(chat.get("id")) == str(review_chat) and cb.startswith("rv:"):
                reply = handle_review_action(ch, state_path.parent / review.FILE, cb, msg, now)
                try:
                    tg_call("answerCallbackQuery", token, {"callback_query_id": cq.get("id"), "text": reply}, retries=0)
                except TelegramError:
                    pass
                continue
            if (
                alert_chat and str(chat.get("id")) == str(alert_chat)
                and (cb.startswith("pub:") or cb.startswith("skip:"))
            ):
                action, _, offer_asin = cb.partition(":")
                reply = handle_offer_action(ch, state_path, state, action, offer_asin, tag, now)
                try:
                    tg_call("answerCallbackQuery", token, {"callback_query_id": cq.get("id"), "text": reply}, retries=0)
                except TelegramError:
                    pass
                continue
            if cb != "like" or not same_chat or not (cq.get("from") or {}).get("id"):
                continue
            asin = next((a for a, e in state.items() if e.get("m") == msg.get("message_id")), None)
            reply = "Votación cerrada"
            if asin:
                votes = state[asin].setdefault("v", [])
                who = voter_hash(token, cq["from"]["id"])
                if who in votes:
                    votes.remove(who)
                    reply = "Voto retirado"
                else:
                    votes.append(who)
                    reply = "¡Gracias por tu voto! 👍"
                changed.add(asin)
            try:  # si pasaron muchos segundos, Telegram ya no lo admite: no importa
                tg_call("answerCallbackQuery", token, {"callback_query_id": cq.get("id"), "text": reply}, retries=0)
            except TelegramError:
                pass
        if len(updates) < 100:
            break
    if n_updates:  # una linea por ejecucion con algo que leer: sirve para saber si las pulsaciones llegan y cuando
        log.info("%s: telegram: %d avisos leidos (%d mensajes, %d botones), siguiente %s",
                 ch.name, n_updates, n_messages, n_buttons, new_offset)
    else:
        log.info("%s: telegram: sin avisos nuevos", ch.name)
    for asin in changed:
        try:
            tg_call("editMessageReplyMarkup", token, {
                "chat_id": chat_id,
                "message_id": state[asin]["m"],
                "reply_markup": json.dumps(build_keyboard(ch, asin, tag, len(state[asin].get("v", [])),
                                                          state[asin].get("u"), state[asin].get("st"))),
            }, retries=0)
        except TelegramError as exc:
            log.info("%s: no se pudo actualizar el contador de %s (%s)", ch.name, asin, exc)
    if new_offset is not None and new_offset != offset:
        set_state_key(state_path, "tg_offset", new_offset)
    if manual_chat:
        pending = _manual_todo(state_path, now)
        fresh = [{"text": t, "t": now.isoformat()} for text in requests_in for t in (manual_links(text) or [text])]
        todo = pending + fresh
        if todo:
            batch, rest = todo[:MANUAL_PER_TICK], todo[MANUAL_PER_TICK:]
            set_state_key(state_path, "manual_todo", rest)
            if rest and fresh:
                _tell(ch, f"Tengo {len(todo)} enlaces: atiendo {MANUAL_PER_TICK} por ejecución (cada 5 min). "
                          f"Te van llegando las vistas previas, quedan {len(rest)}.")
            session = make_session()
            for entry in batch:
                try:
                    log.info("%s: enlace a mano: %s", ch.name,
                             handle_manual_request(ch, state_path, state, entry["text"], tag, now, session))
                except Exception as exc:  # un enlace raro no debe tumbar la ejecucion
                    log.warning("%s: enlace a mano: %s", ch.name, type(exc).__name__)
    if changed:
        set_state_key(state_path, "posted", state)
        log.info("%s: %d mensajes con votos actualizados", ch.name, len(changed))
    return len(changed)


# --------------------------------------------------------------------------
# Ejecucion
# --------------------------------------------------------------------------


def send_alert(ch: Channel, text: str) -> bool:
    """Aviso privado por Telegram. Nunca lanza errores: un aviso que falla no debe parar el bot."""
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    if not token or not chat:
        log.info("%s: sin %s definido; no se envia el aviso", ch.name, ch.alert_chat_env)
        return False
    try:
        tg_call("sendMessage", token, {"chat_id": chat, "text": text}, retries=1)
    except TelegramError as exc:
        log.warning("%s: no se pudo enviar el aviso (%s)", ch.name, exc)
        return False
    return True


def record_problem(ch: Channel, state_path: Path, kind: str, detail: str, now: datetime) -> None:
    """Cuenta un fallo ('fail') o un intento sin candidatos ('empty') y avisa al llegar al umbral."""
    problem = load_problem(state_path)
    key = "fails" if kind == "fail" else "empties"
    problem[key] = int(problem.get(key, 0)) + 1
    problem["last"] = scrub(detail)[:200]
    threshold = ch.alert_after if kind == "fail" else ch.alert_after_empty
    alerted = None
    if isinstance(problem.get("alerted_at"), str):
        try:
            alerted = datetime.fromisoformat(problem["alerted_at"])
        except ValueError:
            alerted = None
    due = alerted is None or now - alerted >= timedelta(minutes=ch.alert_repeat_min)
    if problem[key] >= threshold and due:
        if kind == "fail":
            text = f"⚠️ {problem[key]} fallos seguidos. Ultimo: {problem['last']}. Sigo reintentando."
        else:
            text = (
                f"⚠️ {problem[key]} intentos seguidos sin ningun producto que publicar. "
                "Puede que los filtros sean demasiado estrictos o que Amazon no devuelva resultados."
            )
        if send_alert(ch, text):
            problem["alerted_at"] = now.isoformat()
    set_state_key(state_path, "problem", problem)


def record_success(ch: Channel, state_path: Path) -> None:
    """Tras publicar: pone los contadores a cero y avisa de que todo ha vuelto a la normalidad."""
    problem = load_problem(state_path)
    if not problem:
        return
    if problem.get("alerted_at"):
        send_alert(ch, "✅ Vuelve a publicar con normalidad.")
    set_state_key(state_path, "problem", {})


MONTHS_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
WEEKDAYS_ES = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
SUMMARY_CHUNK = 3500  # Telegram admite 4096 caracteres por mensaje


def summary_messages(entries: list[tuple[str, dict]], day: date, tag: str | None, footer: str = "") -> list[str]:
    """Textos (HTML) del resumen del dia: cabecera y una linea numerada por oferta, en tandas."""
    head = f"📋 <b>Resumen del día · {WEEKDAYS_ES[day.weekday()]} {day.day} {MONTHS_ES[day.month - 1]}</b>"
    sub = f"{len(entries)} oferta{'s' if len(entries) != 1 else ''} publicada{'s' if len(entries) != 1 else ''}"
    lines = []
    for i, (asin, e) in enumerate(entries, 1):
        title = e.get("title", "") or asin
        title = title if len(title) <= 60 else title[:57].rstrip() + "…"
        link = f'<a href="{escape(e.get("u") or affiliate_url(asin, tag), quote=True)}">{escape(title)}</a>'
        emoji = f"{e['e']} " if e.get("e") else ""
        price = f" · {fmt_eur(e['p'])}" if e.get("p") else ""
        disc = f" (−{e['d']} %)" if e.get("d") else ""
        lines.append(f"{i}. {emoji}{link}{price}{disc}")
    chunks: list[list[str]] = [[]]
    size = len(head) + len(sub)
    for line in lines:
        if size + len(line) + 1 > SUMMARY_CHUNK and chunks[-1]:
            chunks.append([])
            size = len(head) + 10
        chunks[-1].append(line)
        size += len(line) + 1
    out = []
    for n, chunk in enumerate(chunks, 1):
        title = head if n == 1 else f"{head} ({n}/{len(chunks)})"
        text = title + ("\n" + sub if n == 1 else "") + "\n\n" + "\n".join(chunk)
        if footer and n == len(chunks):
            text += f"\n\n<i>{escape(footer)}</i>"
        out.append(text)
    if len(out) > 1:
        out[0] = out[0].replace(head, f"{head} (1/{len(out)})", 1)
    return out


WA_CHUNK = 3500  # caracteres por bloque (ya escapados); Telegram admite 4096 por mensaje


def whatsapp_summary_texts(entries: list[tuple[str, dict]], day: date, tag: str | None, footer: str = "") -> list[str]:
    """Resumen del dia en texto plano con el formato de WhatsApp: cabecera en *negrita* y, por oferta, una linea con
    titulo, precio y descuento y debajo el enlace (WhatsApp solo hace clicables las URL escritas). Si no cabe en un
    mensaje de Telegram se parte en varios, cada uno con su (n/N)."""
    n = len(entries)
    head = f"📋 *Resumen del día · {WEEKDAYS_ES[day.weekday()]} {day.day} {MONTHS_ES[day.month - 1]}*"
    sub = f"{n} oferta{'s' if n != 1 else ''} publicada{'s' if n != 1 else ''}"
    items = []
    for i, (asin, e) in enumerate(entries, 1):
        title = (e.get("title", "") or asin).replace("*", "").replace("_", " ").replace("~", "")
        title = title if len(title) <= 70 else title[:67].rstrip() + "…"
        emoji = f"{e['e']} " if e.get("e") else ""
        price = f" · *{fmt_eur(e['p'])}*" if e.get("p") else ""
        disc = f" (−{e['d']} %)" if e.get("d") else ""
        items.append(f"{i}. {emoji}{title}{price}{disc}\n{e.get('u') or affiliate_url(asin, tag)}")
    tail = f"_{footer}_" if footer else ""
    chunks: list[list[str]] = [[]]
    size = len(escape(head + sub)) + 20
    for item in items:
        cost = len(escape(item)) + 2
        if chunks[-1] and size + cost > WA_CHUNK:
            chunks.append([])
            size = len(escape(head)) + 20
        chunks[-1].append(item)
        size += cost
    total = len(chunks)
    out = []
    for k, chunk in enumerate(chunks, 1):
        top = head + (f" ({k}/{total})" if total > 1 else "")
        body = top + ("\n" + sub if k == 1 else "") + "\n\n" + "\n\n".join(chunk)
        if tail and k == total:
            body += "\n\n" + tail
        out.append(body)
    return out


def send_whatsapp_summary(ch: Channel, entries: list[tuple[str, dict]], day: date, tag: str | None) -> bool:
    """Manda a tu chat privado el resumen listo para pegar en WhatsApp. Nunca lanza errores: si falla, el resumen
    del canal ya esta publicado y no se repite."""
    if not ch.whatsapp_summary or not entries:
        return False
    token, chat = get_secret(ch.token_env), get_secret(ch.alert_chat_env)
    if not token or not chat:
        log.info("%s: sin %s definido; no se manda el resumen para WhatsApp", ch.name, ch.alert_chat_env)
        return False
    try:
        for text in whatsapp_summary_texts(entries, day, tag, ch.footer):
            data = {
                "chat_id": chat, "text": f"<pre>{escape(text)}</pre>", "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
            markup = share_markup(None, wa_share_url(text) if ch.wa_button else None, "")
            if markup:  # solo si el texto cabe en el boton (los resumenes largos casi nunca caben)
                try:
                    tg_call("sendMessage", token, {**data, "reply_markup": json.dumps(markup)})
                    sleep(1)
                    continue
                except TelegramError as exc:
                    if exc.ambiguous:
                        raise
                    log.warning("%s: Telegram no acepto el boton de WhatsApp (%s); se envia sin boton", ch.name, exc)
            tg_call("sendMessage", token, data)
            sleep(1)
    except TelegramError as exc:
        log.warning("%s: no se pudo enviar el resumen para WhatsApp (%s)", ch.name, exc)
        return False
    return True


LISTEN_SECONDS = 210   # como mucho esto escuchando toques tras un tick (el siguiente tick llega a los 5 min)
LISTEN_POLL = 10       # cada llamada a Telegram espera hasta estos segundos a que llegue algo


def listen_for_taps(ch: Channel, tag: str | None, deadline: float, clock=time.monotonic,
                    state_dir: Path | None = None) -> int:
    """Mientras haya vistas previas o revisiones de AliExpress sin contestar, escucha a Telegram para atender el
    toque al momento.

    Telegram descarta los toques en botones que no se leen enseguida (pasados un par de minutos ya no llegan); con
    una lectura cada 5 minutos se perdian casi todos. Escuchando tras el tick el toque se atiende en segundos y el
    aviso emergente del boton se ve. Devuelve cuantas lecturas se hicieron."""
    state_path = (state_dir or ROOT / "state") / f"{ch.name}.json"
    reads = 0
    while True:
        now = datetime.now(timezone.utc)
        state_dir_ = state_path.parent
        if not (_manual_items(state_path, now) or _manual_todo(state_path, now)
                or review.has_open(review.load(state_dir_ / review.FILE))):
            break
        left = deadline - clock()
        if left < 2:
            break
        state = load_state(state_path, ch.repeat_days, now)
        before = json.dumps(state, sort_keys=True)
        process_votes(ch, state_path, state, tag, now, poll_timeout=int(min(LISTEN_POLL, left)))
        reads += 1
        if json.dumps(state, sort_keys=True) != before:  # votos en el canal: se guardan sin tocar el resto
            posted = _read_state_file(state_path).get("posted")
            posted = posted if isinstance(posted, dict) else {}
            posted.update(state)
            set_state_key(state_path, "posted", posted)
    return reads


RENEW_WARN_DAYS = (14, 7, 3, 2, 1, 0)  # dias antes de la caducidad en los que se avisa (y cada dia despues)


def renewal_lines(renewals: dict, today: date) -> list[str]:
    """Lineas de aviso para las caducidades que tocan hoy."""
    out = []
    for name, when in sorted(renewals.items(), key=lambda kv: kv[1]):
        left = (date.fromisoformat(when) - today).days
        if left < 0:
            out.append(f"❗ {name}: caducó el {when}. Renuévalo y cambia la fecha en la configuración.")
        elif left == 0:
            out.append(f"❗ {name}: caduca HOY ({when}).")
        elif left in RENEW_WARN_DAYS:
            out.append(f"⏳ {name}: caduca en {left} día{'s' if left != 1 else ''} ({when}).")
    return out


def maybe_send_renewals(ch: Channel, state_path: Path, now: datetime) -> bool:
    """Una vez al dia te recuerda por privado lo que esta a punto de caducar (tokens, claves...)."""
    if not ch.renewals:
        return False
    today = now.astimezone(ZoneInfo(ch.timezone)).date()
    if _read_state_file(state_path).get("renew_day") == today.isoformat():
        return False
    lines = renewal_lines(ch.renewals, today)
    if lines and not send_alert(ch, "🔑 Renovaciones pendientes\n\n" + "\n".join(lines)):
        return False  # se reintenta en el siguiente tick
    set_state_key(state_path, "renew_day", today.isoformat())
    if lines:
        log.info("%s: aviso de renovacion enviado (%d)", ch.name, len(lines))
    return bool(lines)


def maybe_send_summary(ch: Channel, state_path: Path, state: dict, now: datetime) -> bool:
    """Una vez al dia, a partir de 'summary_time', publica en el canal la lista de ofertas del dia."""
    tz = ZoneInfo(ch.timezone)
    local = now.astimezone(tz)
    if local.hour * 60 + local.minute < hhmm(ch.summary_time):
        return False
    day = local.date()
    if _read_state_file(state_path).get("summary_day") == day.isoformat():
        return False
    token, chat_id = get_secret(ch.token_env), get_secret(ch.chat_env)
    if not token or not chat_id:
        return False  # el flujo normal avisa de los secretos que faltan
    entries = sorted(
        ((a, e) for a, e in state.items() if _ts(e).astimezone(tz).date() == day),
        key=lambda ae: _ts(ae[1]),
    )
    if entries:
        try:
            for text in summary_messages(entries, day, get_secret("AMAZON_TAG"), ch.footer):
                tg_call("sendMessage", token, {
                    "chat_id": chat_id, "text": text, "parse_mode": "HTML",
                    "disable_web_page_preview": "true",
                })
                sleep(1)
        except TelegramError as exc:
            log.warning("%s: no se pudo enviar el resumen del dia (%s)", ch.name, exc)
            return False
        log.info("%s: resumen del dia enviado (%d ofertas)", ch.name, len(entries))
        send_whatsapp_summary(ch, entries, day, get_secret("AMAZON_TAG"))
        note(f"{ch.name}: resumen del dia ({len(entries)} ofertas)")
    set_state_key(state_path, "summary_day", day.isoformat())
    return bool(entries)


def note(line: str) -> None:
    """Resumen de una linea: va al mensaje del commit de estado y al resumen de la ejecucion."""
    try:
        with (ROOT / "run_note.txt").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(line + "\n\n")
    except OSError:
        pass


def run_channel(
    ch: Channel,
    *,
    dry_run: bool = False,
    html_file: Path | None = None,
    state_dir: Path | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> int:
    """Devuelve cuantas ofertas se han publicado (o se habrian publicado).

    Con publicacion real y sin 'force', respeta el horario del canal y el intervalo
    entre ofertas; fuera de turno termina sin consultar Amazon.
    """
    state_dir = state_dir or ROOT / "state"
    now = now or datetime.now(timezone.utc)
    state_path = state_dir / f"{ch.name}.json"
    state = load_state(state_path, ch.repeat_days, now)
    publishing = not dry_run and html_file is None

    offer_waiting = ch.manual_offer and _offer_open(state_path, now, ch)
    review_waiting = review.has_open(review.load(state_dir / review.FILE))
    if publishing and (ch.vote_button or offer_waiting or review_waiting or ch.name == REVIEW_CHANNEL):
        process_votes(ch, state_path, state, get_secret("AMAZON_TAG"), now)

    if publishing and ch.name == REVIEW_CHANNEL:
        try:
            send_reviews(ch, state_dir, now)
        except Exception as exc:  # la revision es un extra: no debe parar la publicacion
            log.warning("%s: la lista de revision ha fallado (%s)", ch.name, type(exc).__name__)

    if publishing and not force and ch.summary_time:
        maybe_send_summary(ch, state_path, state, now)

    if publishing and not force and ch.renewals and in_window(now, ch):
        maybe_send_renewals(ch, state_path, now)

    if publishing and not force:
        if not in_window(now, ch):
            log.info("%s: fuera de horario (%s-%s %s)", ch.name, ch.window_start, ch.window_end, ch.timezone)
            if ch.name == REVIEW_CHANNEL and crossamz.night_due(state_dir, now):  # de noche: solo cruces
                cross_amazon(make_session(), state_dir, now, ch, night=True)
            return 0
        next_at = load_next_at(state_path)
        if next_at and now < next_at:
            wait = int((next_at - now).total_seconds() // 60) + 1
            log.info("%s: aun no toca (faltan unos %d min)", ch.name, wait)
            return 0

    tag = get_secret("AMAZON_TAG")
    if not tag:
        log.warning("AMAZON_TAG no definido: los enlaces saldran sin tag de afiliado")

    token = chat_id = None
    if publishing:
        token, chat_id = get_secret(ch.token_env), get_secret(ch.chat_env)
        if not token or not chat_id:
            raise ConfigError(f"{ch.name}: faltan los secretos {ch.token_env} / {ch.chat_env}")

    if publishing and not force and ch.manual_queue and ch.name == REVIEW_CHANNEL and token:
        try:
            if publish_queued(ch, state_path, state, tag, now, token, chat_id, session=None):
                return 1
        except Exception as exc:  # la cola es un extra: si falla, esta franja sigue su camino normal
            log.warning("%s: cola de ofertas a mano: %s", ch.name, type(exc).__name__)

    if publishing and not force and ch.store_daily and token:
        try:
            if publish_store_offer(ch, state_path, state, state_dir, tag, now, token, chat_id):
                return 1
        except Exception as exc:  # las tiendas son un extra: si fallan, esta franja la ocupa Amazon
            log.warning("%s: oferta de tienda: %s", ch.name, type(exc).__name__)

    retry_at = now + timedelta(minutes=ch.retry_minutes)
    rejected = load_rejected(state_path, now)
    cats = load_cats(state_path)
    session = make_session() if html_file is None else None
    use_own = ch.own_history and ch.price_check != "off" and html_file is None
    hist_path = state_dir / "precios_amazon.json"
    hist = pricehist.load(hist_path) if use_own else {"p": {}}
    if ch.categories:
        targets = category_order(ch, cats)[: 1 if html_file else ch.searches_per_run]
    else:
        targets = [None]

    chosen: list[Product] = []
    chosen_cat: dict[str, dict | None] = {}
    rows: list[tuple[Product, str, str]] = []
    # Reserva: ofertas buenas de sobra que se guardan por si Amazon falla (ver maybe_offer)
    keep_reserve = publishing and ch.manual_offer and ch.reserve_size > 0
    reserve = load_reserve(state_path, now, ch, exclude=state) if keep_reserve else []
    need = max(0, ch.reserve_size - len(reserve))
    extras: list[tuple[Product, dict | None]] = []
    known = {d["a"] for d in reserve}
    for idx, cat in enumerate(targets):
        cch = category_channel(ch, cat) if cat else ch
        label = f"{ch.name}/{cat['nombre']}" if cat else ch.name
        if cat and cat.get("busquedas"):
            label += f" ({cch.queries[0]})"
        try:
            products = collect(cch, html_file, session)
        except (Blocked, LocationError) as exc:
            if (isinstance(exc, Blocked) and transient(exc) and publishing and not force
                    and idx < len(targets) - 1):
                # Amazon da 503/429 a rachas: se espera un poco, se cambia de perfil y se prueba otra categoria
                log.warning("%s: %s; se prueba otra categoria tras una pausa", label, exc)
                sleep(random.uniform(*RETRY_PAUSE))
                rotate_profile(session)
                continue
            if publishing and not force:
                save_state(state_path, state, next_at=retry_at, rejected=rejected, cats=cats)  # no insistir
                record_problem(ch, state_path, "fail", str(exc), now)
                try:  # una oferta de reserva para publicar a mano, si hay
                    maybe_offer(ch, state_path, now, tag)
                except Exception as err:
                    log.warning("%s: oferta de reserva: %s", ch.name, type(err).__name__)
            raise
        if cat:
            cats[cat["nombre"]] = now.isoformat()
        check_pages = session is not None and (cch.min_listing_days > 0 or cch.min_history_drop > 0 or cch.price_check != "off")
        skip_why = dict(rejected)  # descartes recordados + los que el historial propio desmiente en esta pasada
        own_refs: dict[str, dict] = {}
        if use_own:
            try:
                if publishing:
                    seen = pricehist.record(hist, {p.asin: p.price for p in products if p.price}, now.date())
                    pricehist.save(hist_path, hist)
                    log.info("%s: precios anotados: %d vistos, %d nuevos, %d productos en el historial",
                             label, seen["vistos"], seen["nuevos"], len(hist["p"]))
                for p in products:
                    ref = pricehist.reference(hist["p"].get(p.asin), now.date())
                    if ref:
                        own_refs[p.asin] = ref
                for p in products:
                    if p.asin in own_refs and not already_posted(p, state, cch, now) and p.asin not in skip_why and eligible(p, cch):
                        why = own_reference_why(own_refs[p.asin], p.price, cch.price_tolerance)
                        if why:
                            skip_why[p.asin] = {"t": now.isoformat(), "why": why}
                log.info("%s: historial propio: %d productos con datos suficientes, %d candidatos descartados por precio alto",
                         label, len(own_refs), len(skip_why) - len(rejected))
            except Exception as exc:  # el historial es una ayuda: nunca debe impedir publicar
                log.warning("%s: historial propio: %s", label, type(exc).__name__)
                own_refs, skip_why = {}, dict(rejected)
        # un sobrante como mucho por categoria, y solo si esa categoria aun no esta en la reserva
        extras_before = len(extras)
        want = 1 if need and not any(d.get("c") == (cat or {}).get("nombre", "") for d in reserve) else 0
        candidates = pick(
            products, cch, state, limit=MAX_PAGE_CHECKS if check_pages else ch.max_posts + want,
            skip=set(skip_why) | known, now=now,
        )
        log.info("%s: %s", label, funnel(products, cch, state, skip=set(skip_why), now=now))

        for p in candidates:
            if len(chosen) >= ch.max_posts and len(extras) - extras_before >= want:
                break
            if p.asin in known or any(p.asin == e.asin for e, _ in extras):
                continue
            if check_pages:
                try:
                    ok, why = listing_ok(session, p, cch, now.date(), own=own_refs.get(p.asin))
                except Exception as exc:  # una ficha que no carga no debe tumbar la ejecucion
                    log.info("%s: %s no se pudo comprobar la ficha (%s); se acepta", label, p.asin, type(exc).__name__)
                    ok, why = True, ""
                if not ok:
                    log.info("%s: descartado %s (%s)", label, p.asin, why)
                    rejected[p.asin] = {"t": now.isoformat(), "why": why}
                    continue
            if len(chosen) < ch.max_posts:
                chosen.append(p)
                chosen_cat[p.asin] = cat
            else:
                extras.append((p, cat))
        rows += [(p, why, cat["nombre"] if cat else "") for p, why in
                 explain(products, cch, state, skip={**skip_why, **rejected}, chosen=chosen, now=now)]
        if chosen:
            break
    try:
        write_report(ROOT / "reports" / f"{ch.name}.csv", rows)
    except OSError as exc:  # el informe es solo ayuda para revisar: nunca debe impedir publicar
        log.info("%s: no se pudo escribir el informe (%s)", ch.name, type(exc).__name__)
    if publishing and not chosen:
        note(f"{ch.name}: sin candidatos ({len(targets)} categorias probadas)" if ch.categories
             else f"{ch.name}: sin candidatos")
    if publishing and not force and not chosen:
        save_state(state_path, state, next_at=retry_at, rejected=rejected, cats=cats)
        record_problem(ch, state_path, "empty", "sin candidatos", now)
    elif publishing:
        save_state(state_path, state, next_at=load_next_at(state_path), rejected=rejected, cats=cats)

    next_post = now + timedelta(minutes=random.uniform(ch.interval_min, ch.interval_max))
    published = 0
    for p in chosen:
        caption = build_caption(p, affiliate_url(p.asin, tag), ch, chosen_cat.get(p.asin))
        if token is None:
            buttons = " | ".join(
                f"[{b['text']}" + (f" -> {b['url']}" if "url" in b else "") + "]"
                for row in build_keyboard(ch, p.asin, tag)["inline_keyboard"] for b in row
            )
            print(f"--- {ch.name} / {p.asin} ---\n{caption}\nBotones: {buttons}\n")
            published += 1
            continue
        photo_url = full_size_image(p.image)
        photo = prepare_image(photo_url)
        try:
            msg_id = send_deal(token, chat_id, caption, photo, photo_url, build_keyboard(ch, p.asin, tag))
        except TelegramError as exc:
            if not exc.ambiguous:
                if not force:
                    record_problem(ch, state_path, "fail", str(exc), now)
                raise
            # Telegram no contesto, pero el mensaje pudo llegar. Se da por publicado (sin id): perder
            # una oferta es mejor que publicarla repetida.
            log.warning("%s: envio sin confirmar (%s); se da por publicado para no repetirlo", ch.name, exc)
            msg_id = None
        cat = chosen_cat.get(p.asin) or {}
        state[p.asin] = {
            "t": datetime.now(timezone.utc).isoformat(),
            "title": p.title[:200],
            "p": p.price,
            "d": p.discount,
            "c": cat.get("nombre", ""),
            "e": cat.get("emoji", ""),
            "m": msg_id,
            "v": [],
            **_web_extra(p),
        }
        if p.via:
            state[p.asin]["s"] = p.via
        if p.before:
            state[p.asin]["pa"] = p.before  # precio de la publicacion anterior
        save_state(state_path, state, next_at=next_post, rejected=rejected, cats=cats)
        published += 1
        where = f"{chosen_cat[p.asin]['nombre']}, " if chosen_cat.get(p.asin) else ""
        src = f", via {p.via}" if p.via else ""
        if p.before:
            src += f", repetida: antes {p.before:.2f}"
        log.info("%s: publicada %s (%s-%d%%%s)", ch.name, p.asin, where, p.discount, src)
        note(f"{ch.name}: publicada {p.asin} ({where}-{p.discount}%{src})")
        record_success(ch, state_path)
        try:  # el texto para X nunca debe estropear una publicacion ya hecha
            maybe_send_x_copy(ch, state_path, p, chosen_cat.get(p.asin), tag, photo, photo_url, now)
        except Exception as err:
            log.warning("%s: texto para X: %s", ch.name, type(err).__name__)
        if published < len(chosen):
            sleep(2)
    if keep_reserve and published:
        fresh = [product_to_dict(e, c, now) for e, c in extras if e.asin not in state]
        kept = [d for d in reserve if d["a"] not in state]
        set_state_key(state_path, "reserve", diversify(fresh + kept, state, ch, now)[: ch.reserve_size])
    if publishing and session is not None and ch.name == REVIEW_CHANNEL:
        cross_amazon(session, state_dir, now, ch)
    return published


def amazon_getter(session: requests.Session, ch: Channel | None):
    """get(url) -> html que, la primera vez, fija la entrega en España si la pagina no la muestra."""
    located = not (ch and ch.require_spain)

    def get(url: str) -> str:
        nonlocal located
        html = fetch(session, url, retries=1)
        if not located and not location_ok(html, ch.postal_code):
            set_location(session, url, html, ch.postal_code)  # LocationError: se para y se reintenta luego
            sleep(random.uniform(2, 4))
            html = fetch(session, url, retries=1)
            if not location_ok(html, ch.postal_code):
                raise LocationError("la pagina sigue sin mostrar España")
        located = True
        return html
    return get


def cross_amazon(session: requests.Session, state_dir: Path, now: datetime, ch: Channel | None = None,
                 night: bool = False) -> None:
    """Cruza unos pocos candidatos de PowerPlanet con Amazon (modo informe). De dia reutiliza la sesion de la
    publicacion; de noche es una sesion nueva y la entrega se fija en España con la primera pagina.
    Nunca debe tumbar la ejecucion."""
    get = amazon_getter(session, ch)

    def search(text: str) -> list[Product]:
        html = get(f"{BASE}/s?k={quote_plus(text)}")
        results = parse_results(html)
        if is_blocked(html, len(results)):
            raise Blocked("captcha o bloqueo")
        return results

    def page(asin: str) -> str:
        return get(f"{BASE}/dp/{asin}")

    try:
        log.info("%s", crossamz.run(state_dir, search, page, price_reference, now, sleep=sleep, night=night))
    except Exception as exc:  # el cruce es un extra
        log.warning("cruce amazon: %s", type(exc).__name__)


def collect_feeds() -> None:
    """Recopila el historial de precios del feed de Awin (una vez al dia). Nunca debe tumbar la ejecucion."""
    url = get_secret(feed.FEED_ENV)
    if not url:
        return
    for part in urlparse(url).path.split("/"):  # la clave de Awin va en la URL: tambien se tapa suelta
        if re.fullmatch(r"[0-9A-Fa-f]{20,}", part):
            register_secret(part)
    try:
        local = datetime.now(ZoneInfo("Europe/Madrid"))
    except ZoneInfoNotFoundError:
        local = datetime.now(timezone.utc)
    today = local.date()
    try:
        log.info("%s", feed.collect(url, ROOT / "state" / "feed_powerplanet.json", today, hour=local.hour))
    except Exception as exc:  # el feed es un extra: sin traceback, que podria llevar la clave
        log.error("feed: error inesperado %s: %s", type(exc).__name__, scrub(str(exc)))


def collect_aliexpress() -> None:
    """Recopila los precios de AliExpress (una vez al dia, en modo informe). Nunca debe tumbar la ejecucion."""
    raw = [get_secret(name) for name in (aliexpress.ENV_KEY, aliexpress.ENV_SECRET, aliexpress.ENV_TRACKING)]
    creds = tuple((value or "").strip() for value in raw)  # un espacio o salto de linea al pegar el secreto rompe la firma
    if not all(creds):
        return
    for value in (*raw[:2], *creds[:2]):
        register_secret(value)
    try:
        local = datetime.now(ZoneInfo("Europe/Madrid"))
    except ZoneInfoNotFoundError:
        local = datetime.now(timezone.utc)
    try:
        log.info("%s", aliexpress.run(creds, ROOT / "state", ROOT / "channels" / "concriterio.json",
                                      local.date(), local.hour, legacy=aliexpress.LEGACY_KEYWORDS))
    except Exception as exc:  # sin traceback: podria llevar la clave
        log.error("aliexpress: error inesperado %s: %s", type(exc).__name__, scrub(str(exc)))


def update_web_feed(ch: Channel, now: datetime, state_dir: Path | None = None) -> bool:
    """Rehace state/ofertas_web.json con lo publicado. Nunca lanza errores: la web es un extra."""
    state_dir = state_dir or ROOT / "state"
    try:
        posted = _read_state_file(state_dir / f"{ch.name}.json").get("posted") or {}
        changed = webfeed.update(state_dir / webfeed.FILE, posted, now, ch.web_feed_days, ch.web_telegram)
    except Exception as exc:
        log.warning("%s: no se pudo actualizar el fichero de la web (%s)", ch.name, type(exc).__name__)
        return False
    if changed:
        log.info("%s: fichero de la web actualizado", ch.name)
    if ch.web_telegram:
        _backfill_web_photos(ch, state_dir)
    return changed


def _backfill_web_photos(ch: Channel, state_dir: Path) -> None:
    """Una sola vez: fotos de las ofertas antiguas sacadas de la vista publica del canal (3 intentos como mucho)."""
    state_path = state_dir / f"{ch.name}.json"
    mark = _read_state_file(state_path).get("web_fotos_tg") or {}
    if not isinstance(mark, dict) or mark.get("hecho") or int(mark.get("intentos", 0)) >= 3:
        return
    try:
        filled = webfeed.backfill_from_telegram(state_dir / webfeed.FILE, ch.web_telegram)
    except Exception as exc:
        log.warning("%s: no se pudieron recuperar las fotos de Telegram (%s)", ch.name, type(exc).__name__)
        set_state_key(state_path, "web_fotos_tg", {"intentos": int(mark.get("intentos", 0)) + 1})
        return
    log.info("%s: fotos recuperadas de Telegram para la web: %d", ch.name, filled)
    set_state_key(state_path, "web_fotos_tg", {"hecho": True, "fotos": filled})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="todos los canales activos")
    group.add_argument("--channel", help="nombre de un canal (aunque este desactivado)")
    ap.add_argument("--dry-run", action="store_true", help="no publica ni guarda estado")
    ap.add_argument("--html", type=Path, help="parsea este HTML en vez de consultar Amazon")
    ap.add_argument("--force", action="store_true", help="ignora horario e intervalo (pruebas manuales)")
    args = ap.parse_args(argv)
    force = args.force or os.environ.get("FORCE_RUN") == "1"

    setup_logging()
    load_dotenv()
    try:
        (ROOT / "run_note.txt").unlink()
    except OSError:
        pass

    if not (args.dry_run or args.html):
        collect_feeds()
        collect_aliexpress()

    if args.channel:
        paths = [ROOT / "channels" / f"{args.channel}.json"]
    else:
        paths = sorted((ROOT / "channels").glob("*.json"))

    failed = 0
    started = time.monotonic()
    for path in paths:
        ch = None
        try:
            ch = load_channel(path)
            if args.all and not ch.enabled:
                continue
            run_channel(ch, dry_run=args.dry_run, html_file=args.html, force=force)
            if ch.name == REVIEW_CHANNEL and not (args.dry_run or args.html or force):
                reads = listen_for_taps(ch, get_secret("AMAZON_TAG"), started + LISTEN_SECONDS)
                if reads:
                    log.info("%s: escuchando toques: %d lecturas", ch.name, reads)
        except Blocked as exc:
            print(f"::warning::Amazon no ha respondido ({scrub(str(exc))})")
            log.warning("%s: bloqueado (%s)", path.stem, exc)
        except LocationError as exc:
            print(f"::warning::No se pudo fijar la entrega en España; no se publica ({scrub(str(exc))})")
            log.warning("%s: ubicacion no fijada (%s)", path.stem, exc)
        except (ConfigError, TelegramError) as exc:
            log.error("%s: %s", path.stem, exc)
            failed += 1
        except Exception as exc:  # sin traceback: podria llevar secretos
            log.error("%s: error inesperado %s: %s", path.stem, type(exc).__name__, scrub(str(exc)))
            failed += 1
            if ch is not None and not (args.dry_run or args.html or force):
                try:
                    record_problem(
                        ch, ROOT / "state" / f"{ch.name}.json", "fail",
                        f"error inesperado {type(exc).__name__}", datetime.now(timezone.utc),
                    )
                except Exception:
                    pass
        if ch is not None and ch.web_feed_days and not (args.dry_run or args.html):
            update_web_feed(ch, datetime.now(timezone.utc))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
