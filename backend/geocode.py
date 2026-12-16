"""Adreso / miesto paieška per Nominatim (OpenStreetMap).

* `countrycodes=lt`, `format=jsonv2`, `limit=1`, aiškus `User-Agent`.
* Globalus throttle: ne daugiau 1 užklausos per sekundę (lock + pauzė),
  kaip reikalauja Nominatim naudojimo taisyklės.
* Talpykla – SQLite `geocode_cache` (TTL 30 d.); pakartotinė paieška į tinklą neina.
* Neigiami rezultatai („nerasta“) kešuojami atmintyje 1 d. (LRU, iki 2000 įrašų;
  geocode_cache schema reikalauja lat/lon, todėl ten jie nerašomi).
* Ne daugiau 3 laukiančių užklausų vienu metu (BoundedSemaphore) – kitos iškart 503,
  kad Nominatim lėtumas neužimtų viso serverio gijų baseino.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import timedelta
from typing import Any, Optional

import httpx

from backend import database as db
from backend import freshness
from backend.scrapers import http_util

log = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
MIN_INTERVAL_S = 1.0
LOCK_WAIT_S = 3.0
CACHE_TTL = timedelta(days=30)
NEGATIVE_TTL_S = 24 * 3600
NEGATIVE_MAX = 2000
MAX_WAITING = 3
TIMEOUT = httpx.Timeout(5.0, connect=3.0)

_lock = threading.Lock()
_slots = threading.BoundedSemaphore(MAX_WAITING)
_negative: "OrderedDict[str, float]" = OrderedDict()
_negative_lock = threading.Lock()
_last_call = 0.0
_sleep = time.sleep
_monotonic = time.monotonic


class GeocodeError(Exception):
    """Nominatim nepasiekiamas / klaida. `unavailable` – tinklo klaida ar perkrova."""

    def __init__(self, message: str, unavailable: bool = True):
        super().__init__(message)
        self.unavailable = unavailable


class GeocodeBusy(GeocodeError):
    pass


def _fetch(query: str) -> Any:
    """Tikra užklausa į Nominatim (testuose pakeičiama monkeypatch)."""
    return http_util.fetch_json(
        NOMINATIM_URL,
        params={"q": query, "countrycodes": "lt", "format": "jsonv2", "limit": 1,
                "accept-language": "lt"},
        headers={"User-Agent": http_util.USER_AGENT},
        timeout=TIMEOUT,
        retries=0,
    )


def _throttled_fetch(query: str) -> Any:
    global _last_call
    busy = "Adreso paieška šiuo metu perkrauta, bandykite po kelių sekundžių."
    if not _slots.acquire(blocking=False):
        raise GeocodeBusy(busy)
    try:
        if not _lock.acquire(timeout=LOCK_WAIT_S):
            raise GeocodeBusy(busy)
        try:
            wait = MIN_INTERVAL_S - (_monotonic() - _last_call)
            if wait > 0:
                _sleep(wait)
            try:
                return _fetch(query)
            finally:
                _last_call = _monotonic()
        finally:
            _lock.release()
    finally:
        _slots.release()


def _negative_hit(q: str) -> bool:
    with _negative_lock:
        t = _negative.get(q)
        if t is None:
            return False
        if _monotonic() - t > NEGATIVE_TTL_S:
            del _negative[q]
            return False
        _negative.move_to_end(q)
        return True


def _remember_negative(q: str) -> None:
    with _negative_lock:
        _negative[q] = _monotonic()
        _negative.move_to_end(q)
        while len(_negative) > NEGATIVE_MAX:
            _negative.popitem(last=False)


def clear_negative_cache() -> None:
    with _negative_lock:
        _negative.clear()


def _cache_valid(row: sqlite3.Row) -> bool:
    created = freshness.parse_iso(row["created_at"])
    return created is not None and freshness.utcnow() - created <= CACHE_TTL


def geocode(conn: sqlite3.Connection, query: str) -> Optional[dict]:
    """Grąžina {'query','lat','lon','display_name','cached'} arba None (nerasta).

    Tinklo / HTTP klaidos atveju – GeocodeError (jei yra pasenusi talpykla,
    grąžinamas jos įrašas kaip atsarginis variantas).
    """
    q = db.normalize_query(query)
    cached = db.get_geocode_cache(conn, q)
    if cached is not None and _cache_valid(cached):
        return _result(q, cached, True)
    if cached is None and _negative_hit(q):
        return None
    try:
        data = _throttled_fetch(q)
    except GeocodeBusy:
        if cached is not None:
            return _result(q, cached, True)
        raise
    except http_util.HttpError as exc:
        log.warning("Nominatim klaida (%s): %s", q, exc)
        if cached is not None:
            return _result(q, cached, True)
        unavailable = exc.status is None or exc.status == 429 or exc.status >= 500
        raise GeocodeError("Adreso paieškos paslauga (Nominatim) laikinai nepasiekiama. "
                           "Įjunkite GPS arba pasirinkite miestą iš sąrašo.",
                           unavailable=unavailable) from None
    hit = _first_hit(data)
    if hit is None:
        _remember_negative(q)
        return None
    lat, lon, name = hit
    try:
        db.set_geocode_cache(conn, q, lat, lon, name)
        conn.commit()
    except sqlite3.Error as exc:
        log.error("Nepavyko įrašyti geocode talpyklos: %s", exc)
        conn.rollback()
    return {"query": q, "lat": lat, "lon": lon, "display_name": name, "cached": False}


def _first_hit(data: Any) -> Optional[tuple[float, float, Optional[str]]]:
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    try:
        lat = float(data[0]["lat"])
        lon = float(data[0]["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    name = data[0].get("display_name")
    return lat, lon, name if isinstance(name, str) else None


def _result(q: str, row: sqlite3.Row, cached: bool) -> dict:
    return {"query": q, "lat": row["lat"], "lon": row["lon"],
            "display_name": row["display_name"], "cached": cached}
