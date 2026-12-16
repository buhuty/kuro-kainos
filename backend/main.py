"""„Kuro Sargas“ FastAPI serveris.

Paleidimas:
    .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8000

Aplinkos kintamieji:
    KURO_DB_PATH            – SQLite failas (numatyta backend/data/kuro_sargas.db)
    DISABLE_SCHEDULER=1     – išjungia fono planuoklį (testams)
    KURO_SYNC_INTERVAL_H    – sinchronizavimo intervalas valandomis (numatyta 2)
    KURO_ADMIN_TOKEN        – jei nustatytas, POST /api/refresh reikalauja X-Admin-Token
    KURO_CORS_ORIGINS       – papildomi CORS origin'ai (kableliais)
    KURO_RATE_LIMIT         – API užklausų per min. vienam IP (numatyta 120)
    KURO_GEOCODE_RATE_LIMIT – /api/geocode užklausų per min. vienam IP (numatyta 20)
    KURO_DEBUG=1            – įjungia /api/docs ir /api/openapi.json

SVARBU: paleisti tik su VIENU workeriu (be `--workers N`). Planuoklis, rate limit,
rankinio atnaujinimo apsauga ir Nominatim ≤1 užkl./s ribojimas laikomi proceso
atmintyje – keli workeriai juos padaugintų (N sinchronizacijų, N užkl./s į Nominatim).

Duomenų bazės ryšiai: kiekvienai užklausai atidaromas atskiras sqlite ryšys
(dependency su yield), planuoklio darbas naudoja savo atskirą ryšį.
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
import math
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import database as db
from backend import freshness
from backend import geocode as geo
from backend import prices as prices_q
from backend.scrapers import run_all

log = logging.getLogger("kuro_sargas.api")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

FUEL_PATTERN = "^(95|98|D|LPG)$"
SORT_PATTERN = "^(price|distance|updated)$"
BATCH_MAX = 50
REFRESH_COOLDOWN_S = 10 * 60
REFRESH_MIN_SYNC_AGE = timedelta(minutes=15)
MAX_SANE_PRICE = 1000.0
FIRST_RUN_DELAY_S = 30
DEFAULT_CORS = [
    "capacitor://localhost",
    "http://localhost",
    "https://localhost",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
EV_POWER_PATTERN = "^(all|AC|DC|HPC)$"
EV_CONN_PATTERN = "^(all|CCS2|TYPE2|CHADEMO)$"
EV_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,8}:[0-9]{1,9}$")
EV_BATCH_MAX = 50
EV_PRICE_MIN, EV_PRICE_MAX = 0.05, 2.5
EV_PC_SETS = {"all": None, "AC": ("AC",), "DC": ("DC", "HPC"), "HPC": ("HPC",)}
EV_PC_MASK = {"all": 7, "AC": 1, "DC": 6, "HPC": 4}
EV_CONN_MASK = {"all": 15, "CCS2": 1, "TYPE2": 2, "CHADEMO": 4}
ATTRIBUTION = {
    "stations": "© OpenStreetMap contributors (ODbL)",
    "prices": "Lietuvos energetikos agentūra – degalukainos.ena.lt",
    "geocode": "Nominatim / © OpenStreetMap contributors",
}


# --------------------------------------------------------------------------
# Pagalbinės funkcijos
# --------------------------------------------------------------------------
def fold(text: Optional[str]) -> Optional[str]:
    """Raidžių dydžio ir diakritikos nejautri forma: „Šiauliai“ -> „siauliai“."""
    if text is None:
        return None
    nfkd = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def _now() -> datetime:
    """Dabartinis laikas (testuose galima monkeypatch)."""
    return freshness.utcnow()


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


_init_lock = threading.Lock()
_initialized_paths: set[str] = set()


def open_db() -> sqlite3.Connection:
    """Naujas ryšys su užregistruota `kuro_fold()` SQL funkcija; schema sukuriama 1 k."""
    path = db.get_db_path()
    conn = db.get_connection(path)
    conn.create_function("kuro_fold", 1, fold, deterministic=True)
    prices_q.register_sql_functions(conn)
    if path not in _initialized_paths:
        with _init_lock:
            if path not in _initialized_paths:
                db.init_db(conn)
                _initialized_paths.add(path)
    return conn


def get_db() -> Iterator[sqlite3.Connection]:
    conn = open_db()
    try:
        yield conn
    finally:
        conn.close()


def _station_base(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "brand": row["brand"],
        "address": row["address"],
        "city": row["city"],
        "lat": row["lat"],
        "lon": row["lon"],
        "source": row["source"],
    }


LAST_CHANGE_SQL = prices_q.LAST_CHANGE_SQL
EFFECTIVE_UPDATED_SQL = prices_q.EFFECTIVE_UPDATED_SQL


def _prices_for(conn: sqlite3.Connection, ids: list[int], now: datetime) -> dict[int, dict]:
    """{station_id: {'95': obj|None, '98': ..., 'D': ..., 'LPG': ...}}."""
    out: dict[int, dict] = {sid: {f: None for f in db.FUELS} for sid in ids}
    for r in prices_q.current_price_rows(conn, ids):
        out[r["station_id"]][r["fuel"]] = freshness.price_object(r, now)
    return out


def _stations_payload(conn, rows: list[sqlite3.Row], now: datetime,
                      fuel: Optional[str] = None,
                      distances: Optional[dict[int, float]] = None) -> list[dict]:
    prices = _prices_for(conn, [r["id"] for r in rows], now)
    result = []
    for r in rows:
        st = _station_base(r)
        if distances is not None:
            st["distance_km"] = round(distances[r["id"]], 2)
        st["prices"] = prices[r["id"]]
        if fuel is not None:
            st["selected_price"] = st["prices"][fuel]
        result.append(st)
    return result


def _get_station_row(conn, station_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Degalinė nerasta.")
    return row


# --------------------------------------------------------------------------
# Rate limit (in-memory, per IP, slenkantis 60 s langas)
# --------------------------------------------------------------------------
def _ip(host: Optional[str]):
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def client_key(host: Optional[str]) -> str:
    """Rate limit raktas: IPv4 – adresas, IPv6 – /64 tinklas (klientas paprastai
    valdo visą /64, todėl adresų kaitaliojimas limito neapeina)."""
    ip = _ip(host)
    if ip is None:
        return host or "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


def is_loopback(host: Optional[str]) -> bool:
    ip = _ip(host)
    return ip is not None and ip.is_loopback


class RateLimiter:
    """Slenkančio lango limitas; raktų skaičius ribotas LRU principu
    (išmetamas seniausiai naudotas raktas, ne visa lentelė)."""

    def __init__(self, limit: int, window_s: float = 60.0, max_keys: int = 5000):
        self.limit = limit
        self.window = window_s
        self.max_keys = max_keys
        self._hits: "OrderedDict[str, deque]" = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str) -> Optional[int]:
        """None – leidžiama; kitaip – Retry-After sekundėmis."""
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                q = self._hits[key] = deque()
                while len(self._hits) > self.max_keys:
                    self._hits.popitem(last=False)
            else:
                self._hits.move_to_end(key)
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.limit:
                return max(1, int(self.window - (now - q[0])) + 1)
            q.append(now)
            return None


# --------------------------------------------------------------------------
# Sinchronizacija (planuoklis + rankinis paleidimas)
# --------------------------------------------------------------------------
class SyncRunner:
    """Užtikrina, kad vienu metu vyktų tik viena sinchronizacija."""

    def __init__(self):
        self._lock = threading.Lock()
        self.running = False
        self.last_started: Optional[str] = None
        self.last_finished: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_manual_mono: Optional[float] = None

    def run(self, trigger: str = "scheduler") -> bool:
        """Vykdo sync_all su atskiru ryšiu. False – jau vyksta kita sinchronizacija."""
        if not self._lock.acquire(blocking=False):
            log.info("Sinchronizacija (%s) praleista – jau vyksta", trigger)
            return False
        self.running = True
        self.last_started = db.utcnow_iso()
        conn = None
        try:
            conn = open_db()
            res = run_all.sync_all(conn)
            self.last_error = None
            log.info("Sinchronizacija (%s) baigta: osm=%s, kainos=%s", trigger,
                     _short(res.get("osm")), {k: _short(v) for k, v in res.get("prices", {}).items()})
        except Exception as exc:  # noqa: BLE001 – planuoklio klaidos tik log'inamos
            self.last_error = str(exc)[:500]
            log.exception("Sinchronizacija (%s) nepavyko: %s", trigger, exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self.last_finished = db.utcnow_iso()
            self.running = False
            self._lock.release()
        return True

    def start_background(self, trigger: str) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(trigger,), name="kuro-sync", daemon=True)
        t.start()
        return t


def _short(v: Any) -> Any:
    if isinstance(v, dict):
        return v.get("status")
    if isinstance(v, list):
        return [x.get("status") for x in v if isinstance(x, dict)]
    return v


def _needs_early_sync(interval_h: float) -> bool:
    """DB tuščia arba paskutinė sėkminga kainų sinchronizacija senesnė nei intervalas."""
    conn = open_db()
    try:
        if conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 0:
            return True
        last = conn.execute(
            "SELECT MAX(finished_at) FROM sync_log WHERE job NOT IN ('osm', 'ev') "
            "AND status IN ('ok', 'partial')").fetchone()[0]
        dt = freshness.parse_iso(last)
        return dt is None or freshness.utcnow() - dt > timedelta(hours=interval_h)
    finally:
        conn.close()


def _start_scheduler(runner: SyncRunner):
    from apscheduler.schedulers.background import BackgroundScheduler

    interval_h = float(_env_int("KURO_SYNC_INTERVAL_H", 2))
    sched = BackgroundScheduler(timezone=timezone.utc)
    try:
        early = _needs_early_sync(interval_h)
    except sqlite3.Error as exc:
        log.error("Nepavyko patikrinti DB būsenos: %s", exc)
        early = True
    first = datetime.now(timezone.utc) + (
        timedelta(seconds=FIRST_RUN_DELAY_S) if early else timedelta(hours=interval_h))
    sched.add_job(runner.run, "interval", hours=interval_h, id="sync_all",
                  name="Kainų sinchronizacija", next_run_time=first,
                  max_instances=1, coalesce=True, misfire_grace_time=600,
                  kwargs={"trigger": "scheduler"})
    sched.start()
    log.info("Planuoklis įjungtas: kas %.0f val., pirmas paleidimas %s", interval_h,
             first.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return sched


# --------------------------------------------------------------------------
# Aplikacija
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# EV stotelės (7 etapas): pagalbinės funkcijos
# --------------------------------------------------------------------------
def _ev_groups(row: sqlite3.Row) -> list[dict]:
    """connectors_json -> grupių sąrašas (sugadintas JSON -> tuščias)."""
    try:
        cn = json.loads(row["connectors_json"])
    except (TypeError, ValueError):
        return []
    return [c for c in cn if isinstance(c, dict)][:8] if isinstance(cn, list) else []


def _ev_match(groups: list[dict], power: str, connector: str) -> list[dict]:
    pcs = EV_PC_SETS[power]
    return [g for g in groups
            if (pcs is None or g.get("pc") in pcs)
            and (connector == "all" or g.get("t") == connector)]


def _ev_occupancy(a: int, t: int, d: int, u: int) -> str:
    if t == 0 or u == t:
        return "unknown"
    if a > 0:
        return "available"
    if d == t:
        return "down"
    return "busy"


def _ev_payload(row: sqlite3.Row, groups: list[dict], matched: list[dict],
                distance: Optional[float] = None) -> dict[str, Any]:
    priced = [g for g in matched if isinstance(g.get("p"), (int, float)) and g["p"] >= 0]
    cheapest = min(priced, key=lambda g: g["p"]) if priced else None
    min_price = round(float(cheapest["p"]), 3) if cheapest else None
    fee_g = cheapest if cheapest and cheapest.get("fee") else None
    a, t = row["available_count"], row["total_count"]
    d, u = row["down_count"], row["unknown_count"]
    out: dict[str, Any] = {
        "id": row["ev_key"], "name": row["name"], "operator": row["operator"],
        "address": row["address"], "city": row["city"],
        "lat": row["lat"], "lon": row["lon"],
        "max_kw": int(round(row["max_kw"])) if row["max_kw"] else None,
        "power_class": row["power_class"],
        "min_price": min_price, "is_free": min_price == 0,
        "has_extra_fee": fee_g is not None,
        "fee_note": fee_g.get("fn") if fee_g else None,
        "available": a, "total": t, "down": d, "unknown": u,
        "occupancy": _ev_occupancy(a, t, d, u),
        "connectors": [{
            "type": g.get("t"), "power_class": g.get("pc"), "max_kw": g.get("kw"),
            "price_kwh": g.get("p"), "has_extra_fee": bool(g.get("fee")),
            "fee_note": g.get("fn") if g.get("fee") else None,
            "time_of_day": bool(g.get("tod")),
            "available": g.get("a", 0), "total": g.get("n", 0),
        } for g in groups],
        "updated_at": row["updated_at_source"], "checked_at": row["checked_at"],
    }
    if distance is not None:
        out["distance_km"] = round(distance, 2)
    return out


def _ev_group_kw(g: dict) -> float:
    kw = g.get("kw")
    return float(kw) if isinstance(kw, (int, float)) else -1.0


def _ev_status(conn: sqlite3.Connection, now: datetime) -> dict[str, Any]:
    n = conn.execute("SELECT COUNT(*) FROM ev_stations").fetchone()[0]
    last = conn.execute(
        "SELECT MAX(finished_at) FROM sync_log WHERE job = 'ev' "
        "AND status IN ('ok', 'partial')").fetchone()[0]
    latest = conn.execute(
        "SELECT status FROM sync_log WHERE job = 'ev' ORDER BY id DESC LIMIT 1").fetchone()
    dt = freshness.parse_iso(last)
    age = max(0, int((now - dt).total_seconds() // 60)) if dt else None
    return {"stations": n, "last_sync": last,
            "ok": bool(latest and latest["status"] in ("ok", "partial")),
            "age_minutes": age}


def create_app() -> FastAPI:
    runner = SyncRunner()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not logging.getLogger().handlers:  # uvicorn konfigūruoja tik savo logger'ius
            logging.basicConfig(level=logging.INFO,
                                format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        try:
            open_db().close()  # schema
        except sqlite3.Error as exc:
            log.error("DB inicializacija nepavyko: %s", exc)
        sched = None
        if os.environ.get("DISABLE_SCHEDULER", "").strip() not in ("1", "true", "yes"):
            try:
                sched = _start_scheduler(runner)
            except Exception as exc:  # noqa: BLE001
                log.exception("Planuoklio nepavyko paleisti: %s", exc)
        else:
            log.info("Planuoklis išjungtas (DISABLE_SCHEDULER)")
        app.state.scheduler = sched
        try:
            yield
        finally:
            if sched is not None:
                sched.shutdown(wait=False)
            app.state.scheduler = None

    debug = os.environ.get("KURO_DEBUG", "").strip() in ("1", "true", "yes")
    app = FastAPI(title="Kuro Sargas API", version="0.2.0", lifespan=lifespan,
                  docs_url="/api/docs" if debug else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if debug else None)
    geo.clear_negative_cache()
    refresh_lock = threading.Lock()
    app.state.runner = runner
    app.state.scheduler = None
    app.state.api_limiter = RateLimiter(_env_int("KURO_RATE_LIMIT", 120))
    app.state.geocode_limiter = RateLimiter(_env_int("KURO_GEOCODE_RATE_LIMIT", 20))

    # ---------------- klaidos ----------------
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        if exc.status_code == 404 and detail in (None, "Not Found"):
            detail = "Nerasta."
        elif exc.status_code == 405 and detail in (None, "Method Not Allowed"):
            detail = "Metodas neleidžiamas."
        return JSONResponse({"detail": detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        parts = []
        errors = []
        for e in exc.errors():
            loc = [str(x) for x in e.get("loc", ()) if x not in ("query", "path", "body")]
            field = ".".join(loc) or "?"
            parts.append(field)
            errors.append({"field": field, "type": e.get("type"), "msg": e.get("msg")})
        return JSONResponse(
            {"detail": f"Netinkami užklausos parametrai: {', '.join(dict.fromkeys(parts))}.",
             "errors": errors}, status_code=422)

    @app.exception_handler(sqlite3.Error)
    async def db_error(request: Request, exc: sqlite3.Error):
        log.error("DB klaida %s: %s", request.url.path, exc)
        return JSONResponse({"detail": "Duomenų bazė laikinai nepasiekiama."}, status_code=503)

    # ---------------- middleware ----------------
    @app.middleware("http")
    async def rate_limit_and_headers(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and request.method != "OPTIONS":
            ip = client_key(request.client.host if request.client else None)
            retry = app.state.api_limiter.hit(ip)
            if retry is None and path == "/api/geocode":
                retry = app.state.geocode_limiter.hit(ip)
            if retry is not None:
                resp = JSONResponse(
                    {"detail": "Per daug užklausų. Bandykite vėliau.", "retry_after": retry},
                    status_code=429, headers={"Retry-After": str(retry)})
                _security_headers(resp, path)
                return resp
        try:
            resp = await call_next(request)
        except Exception as exc:  # noqa: BLE001 – nenumatyta klaida -> JSON 500
            log.exception("Nenumatyta klaida %s %s: %s", request.method, path, exc)
            resp = JSONResponse({"detail": "Vidinė serverio klaida."}, status_code=500)
        _security_headers(resp, path)
        return resp

    extra = [o.strip() for o in os.environ.get("KURO_CORS_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(dict.fromkeys(DEFAULT_CORS + extra)),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-Admin-Token"],
        allow_credentials=False,
        max_age=600,
    )

    # ---------------- API ----------------
    @app.get("/api/nearby")
    def nearby(
        lat: float = Query(..., ge=-90, le=90),
        lon: float = Query(..., ge=-180, le=180),
        radius_km: float = Query(5.0, ge=0.5, le=50),
        fuel: str = Query("D", pattern=FUEL_PATTERN),
        sort: str = Query("price", pattern=SORT_PATTERN),
        limit: int = Query(100, ge=1, le=200),
        only_priced: bool = Query(False),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        now = _now()
        found = db.find_stations_within(conn, lat, lon, radius_km)
        rows = [r for r, _ in found]
        dist = {r["id"]: d for r, d in found}
        stations = _stations_payload(conn, rows, now, fuel, dist)
        if only_priced:
            stations = [s for s in stations if s["selected_price"] is not None]
        priced = [s for s in stations if s["selected_price"] is not None]
        unpriced = [s for s in stations if s["selected_price"] is None]
        unpriced.sort(key=lambda s: s["distance_km"])
        if sort == "price":
            priced.sort(key=lambda s: (s["selected_price"]["price"], s["distance_km"]))
            stations = priced + unpriced
        elif sort == "updated":
            priced.sort(key=lambda s: (s["selected_price"]["age_minutes"]
                                       if s["selected_price"]["age_minutes"] is not None
                                       else 10 ** 9, s["distance_km"]))
            stations = priced + unpriced
        else:
            stations.sort(key=lambda s: s["distance_km"])
        total = len(stations)
        return {
            "lat": lat, "lon": lon, "radius_km": radius_km, "fuel": fuel, "sort": sort,
            "count": min(total, limit), "total": total, "priced": len(priced),
            "generated_at": freshness.to_iso(now),
            "stations": stations[:limit],
        }

    @app.get("/api/cheapest-lt")
    def cheapest_lt(
        fuel: str = Query("D", pattern=FUEL_PATTERN),
        limit: int = Query(10, ge=1, le=50),
        max_age_days: int = Query(3, ge=0, le=365),
        city: Optional[str] = Query(None, max_length=60),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        now = _now()
        where = ["cp.fuel = ?", f"cp.price > 0 AND cp.price < {MAX_SANE_PRICE}"]
        params: list[Any] = [fuel]
        if max_age_days > 0:
            where.append(f"{EFFECTIVE_UPDATED_SQL} >= ?")
            params.append(freshness.to_iso(now - timedelta(days=max_age_days)))
        city_f = fold(city) if city else None
        if city_f:
            where.append("kuro_fold(s.city) = ?")
            params.append(city_f)
        params.append(limit)
        rows = conn.execute(
            "SELECT s.* FROM current_prices cp JOIN stations s ON s.id = cp.station_id "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY cp.price ASC, {EFFECTIVE_UPDATED_SQL} DESC, s.id "
            "LIMIT ?", params).fetchall()
        stations = _stations_payload(conn, rows, now, fuel)
        for i, s in enumerate(stations, 1):
            s["rank"] = i
        return {
            "fuel": fuel, "limit": limit, "max_age_days": max_age_days,
            "city": city if city_f else None, "count": len(stations),
            "generated_at": freshness.to_iso(now), "stations": stations,
        }

    @app.get("/api/cities")
    def cities(conn: sqlite3.Connection = Depends(get_db)):
        groups: dict[str, dict] = {}
        for r in conn.execute(
            "SELECT city, COUNT(*) AS n FROM stations WHERE city IS NOT NULL AND city != '' "
            "GROUP BY city"):
            key = fold(r["city"])
            g = groups.setdefault(key, {"city": r["city"], "count": 0, "_best": 0})
            g["count"] += r["n"]
            if r["n"] > g["_best"]:  # dažniausia rašyba
                g["city"], g["_best"] = r["city"], r["n"]
        items = sorted(groups.values(), key=lambda g: (-g["count"], g["city"]))
        return {"count": len(items),
                "cities": [{"city": g["city"], "count": g["count"]} for g in items]}

    @app.get("/api/station/{station_id}")
    def station(station_id: int = Path(..., ge=1, le=2 ** 62),
                conn: sqlite3.Connection = Depends(get_db)):
        row = _get_station_row(conn, station_id)
        return _stations_payload(conn, [row], _now())[0]

    @app.get("/api/station/{station_id}/history")
    def station_history(
        station_id: int = Path(..., ge=1, le=2 ** 62),
        fuel: str = Query("D", pattern=FUEL_PATTERN),
        days: int = Query(30, ge=1, le=90),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        row = _get_station_row(conn, station_id)
        now = _now()
        since = freshness.to_iso(now - timedelta(days=days))
        points = [
            {"t": r["recorded_at"], "price": round(r["price"], 3)}
            for r in conn.execute(
                "SELECT price, recorded_at FROM price_history "
                "WHERE station_id = ? AND fuel = ? AND recorded_at >= ? "
                "ORDER BY recorded_at, id", (station_id, fuel, since))
        ]
        # Kaina, galiojusi lango pradžioje (paskutinis įrašas prieš langą),
        # pažymima carried=true – grafikas prasideda nuo lango pradžios.
        prior = conn.execute(
            "SELECT price FROM price_history WHERE station_id = ? AND fuel = ? "
            "AND recorded_at < ? ORDER BY recorded_at DESC, id DESC LIMIT 1",
            (station_id, fuel, since)).fetchone()
        changes = len(points)  # realūs (ne carried) įrašai lange
        if prior is not None:
            points.insert(0, {"t": since, "price": round(prior["price"], 3), "carried": True})
        now_iso = freshness.to_iso(now)
        # Galinis carried taškas ties „dabar“ – linija tęsiasi iki šiandien.
        if points and points[-1]["t"] < now_iso:
            points.append({"t": now_iso, "price": points[-1]["price"], "carried": True})
        prices = [p["price"] for p in points]
        # Pakanka duomenų grafikui: >= 2 realūs pokyčiai lange ARBA kaina žinoma
        # bent 1 d. (pirmas taškas, įsk. carried lango pradžią, senesnis nei 24 val.).
        first_t = freshness.parse_iso(points[0]["t"]) if points else None
        enough = changes >= 2 or (first_t is not None and now - first_t >= timedelta(days=1))
        current = _prices_for(conn, [station_id], now)[station_id][fuel]
        return {
            "station_id": station_id, "name": row["name"], "brand": row["brand"],
            "fuel": fuel, "days": days, "from": since, "to": now_iso,
            "count": len(points), "changes": changes,
            "min": min(prices) if prices else None,
            "max": max(prices) if prices else None,
            "enough_data": enough,
            "message": None if enough else "Kaupiama istorija",
            "current": current,
            "points": points,
        }

    @app.get("/api/stations/batch")
    def stations_batch(ids: str = Query(..., min_length=1, max_length=600),
                       conn: sqlite3.Connection = Depends(get_db)):
        parts = [x.strip() for x in ids.split(",") if x.strip()]
        if not all(x.isascii() and x.isdigit() and len(x) <= 19 for x in parts):
            raise HTTPException(400, "Parametras ids turi būti kableliais atskirti skaičiai, "
                                     "pvz. ids=1,2,3.")
        parsed = [int(x) for x in parts]
        parsed = list(dict.fromkeys(parsed))
        if not parsed:
            raise HTTPException(400, "Nenurodytas nė vienas degalinės id.")
        if len(parsed) > BATCH_MAX:
            raise HTTPException(400, f"Per daug degalinių: daugiausia {BATCH_MAX} vienu kartu.")
        if any(i < 1 or i > 2 ** 62 for i in parsed):
            raise HTTPException(400, "Netinkamas degalinės id.")
        marks = ",".join("?" * len(parsed))
        by_id = {r["id"]: r for r in conn.execute(
            f"SELECT * FROM stations WHERE id IN ({marks})", parsed)}
        rows = [by_id[i] for i in parsed if i in by_id]
        return {"count": len(rows),
                "missing": [i for i in parsed if i not in by_id],
                "stations": _stations_payload(conn, rows, _now())}

    @app.get("/api/geocode")
    def geocode_ep(q: str = Query(..., min_length=2, max_length=120),
                   conn: sqlite3.Connection = Depends(get_db)):
        if len(db.normalize_query(q)) < 2:
            raise HTTPException(400, "Per trumpa paieškos užklausa (min. 2 simboliai).")
        try:
            res = geo.geocode(conn, q)
        except geo.GeocodeError as exc:
            raise HTTPException(503 if exc.unavailable else 502, str(exc)) from None
        if res is None:
            raise HTTPException(404, "Adresas nerastas. Patikslinkite paiešką "
                                     "(pvz. „Gedimino pr. 1, Vilnius“).")
        return res

    @app.get("/api/stats/daily")
    def stats_daily(fuel: str = Query("D", pattern=FUEL_PATTERN),
                    days: int = Query(30, ge=0, le=3650),
                    conn: sqlite3.Connection = Depends(get_db)):
        """Kasdienė Lietuvos kuro kainų statistika (žemiausia / vidurkis / aukščiausia).

        `days=0` grąžina visą sukauptą statistiką (neribotai). Jei šios dienos
        įrašas dar neužfiksuotas `daily_stats`, bet DB jau turi šviežių kainų –
        paskaičiuojamas gyvas šios dienos taškas (tik skaitymui).
        """
        now = _now()
        today = db.local_date_str(now)
        if days > 0:
            since = db.local_date_str(now - timedelta(days=days - 1))
            rows = conn.execute(
                """SELECT date, fuel, min_price, max_price, avg_price, median_price,
                          min_station_name, min_city, max_station_name, max_city,
                          station_count, updated_at
                     FROM daily_stats
                    WHERE fuel = ? AND date >= ?
                    ORDER BY date ASC""",
                (fuel, since),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT date, fuel, min_price, max_price, avg_price, median_price,
                          min_station_name, min_city, max_station_name, max_city,
                          station_count, updated_at
                     FROM daily_stats
                    WHERE fuel = ?
                    ORDER BY date ASC""",
                (fuel,),
            ).fetchall()

        def _ok(v: Any) -> Optional[float]:
            """Baigtinis skaičius db.STATS_MIN_PRICE..STATS_MAX_PRICE, kitaip None."""
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return None
            f = float(v)
            if not math.isfinite(f) or not (db.STATS_MIN_PRICE <= f <= db.STATS_MAX_PRICE):
                return None
            return round(f, 3)

        points = []
        for r in rows:
            min_p = _ok(r["min_price"])
            max_p = _ok(r["max_price"])
            avg_p = _ok(r["avg_price"])
            if min_p is None or max_p is None or avg_p is None:
                continue  # sugadinta eilutė – praleidžiama
            med_p = _ok(r["median_price"])
            points.append({
                "date": r["date"],
                "min_price": min_p,
                "max_price": max_p,
                "avg_price": avg_p,
                "median_price": med_p,
                "spread": round(max(0.0, max_p - min_p), 3),
                "min_station": r["min_station_name"],
                "min_city": r["min_city"],
                "max_station": r["max_station_name"],
                "max_city": r["max_city"],
                "station_count": int(r["station_count"] or 0),
                "updated_at": r["updated_at"],
            })

        # Jei šiandienos eilutės dar nėra (pvz., DB užpildyta prieš atnaujinimą) –
        # paskaičiuojamas gyvas tik skaitymui skirtas šios dienos taškas.
        if not points or points[-1]["date"] < today:
            snap = db.compute_daily_snapshot(conn, now=now).get(fuel)
            if snap and None not in (_ok(snap["min_price"]), _ok(snap["max_price"]), _ok(snap["avg_price"])):
                snap = dict(snap, median_price=_ok(snap["median_price"]))
                points.append({
                    "date": snap["date"],
                    "min_price": snap["min_price"],
                    "max_price": snap["max_price"],
                    "avg_price": snap["avg_price"],
                    "median_price": snap["median_price"],
                    "spread": round(max(0.0, snap["max_price"] - snap["min_price"]), 3),
                    "min_station": snap["min_station_name"],
                    "min_city": snap["min_city"],
                    "max_station": snap["max_station_name"],
                    "max_city": snap["max_city"],
                    "station_count": snap["station_count"],
                    "updated_at": snap["updated_at"],
                })

        latest = points[-1] if points else None
        period = None
        if points:
            mins = [p["min_price"] for p in points]
            maxs = [p["max_price"] for p in points]
            avgs = [p["avg_price"] for p in points]
            period = {
                "from": points[0]["date"],
                "to": points[-1]["date"],
                "min_price": min(mins),
                "max_price": max(maxs),
                "avg_price": round(sum(avgs) / len(avgs), 3),
            }
        return {
            "fuel": fuel,
            "days": days,
            "count": len(points),
            "enough_data": len(points) >= 2,
            "latest": latest,
            "period": period,
            "points": points,
            "generated_at": freshness.to_iso(now),
        }

    # ---------------- EV stotelės ----------------
    @app.get("/api/ev/nearby")
    def ev_nearby(
        lat: float = Query(..., ge=-90, le=90),
        lon: float = Query(..., ge=-180, le=180),
        radius_km: float = Query(5.0, ge=0.5, le=50),
        power: str = Query("all", pattern=EV_POWER_PATTERN),
        connector: str = Query("all", pattern=EV_CONN_PATTERN),
        available_only: bool = Query(False),
        sort: str = Query("price", pattern="^(price|distance|power)$"),
        limit: int = Query(100, ge=1, le=200),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        now = _now()
        min_lat, max_lat, min_lon, max_lon = db.bounding_box(lat, lon, radius_km)
        rows = conn.execute(
            "SELECT * FROM ev_stations WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
            "AND (pc_mask & ?) != 0 AND (conn_mask & ?) != 0",
            (min_lat, max_lat, min_lon, max_lon,
             EV_PC_MASK[power], EV_CONN_MASK[connector])).fetchall()
        items = []
        for r in rows:
            dist = db.haversine_km(lat, lon, r["lat"], r["lon"])
            if dist > radius_km:
                continue
            groups = _ev_groups(r)
            matched = _ev_match(groups, power, connector)
            if not matched:
                continue
            if available_only and r["available_count"] <= 0:
                continue
            items.append((r, groups, matched, dist))
        total = len(items)

        def price_of(it):
            ps = [g["p"] for g in it[2] if isinstance(g.get("p"), (int, float))]
            return min(ps) if ps else None

        priced_n = sum(1 for it in items if price_of(it) is not None)
        if sort == "price":
            items.sort(key=lambda it: (price_of(it) is None,
                                       price_of(it) if price_of(it) is not None else 0.0,
                                       it[3], it[0]["ev_key"]))
        elif sort == "power":
            items.sort(key=lambda it: (-max((_ev_group_kw(g) for g in it[2]), default=-1.0),
                                       it[3], it[0]["ev_key"]))
        else:
            items.sort(key=lambda it: (it[3], it[0]["ev_key"]))
        return {
            "lat": lat, "lon": lon, "radius_km": radius_km, "power": power,
            "connector": connector, "sort": sort,
            "count": min(total, limit), "total": total, "priced": priced_n,
            "generated_at": freshness.to_iso(now),
            "stations": [_ev_payload(r, g, m, d) for r, g, m, d in items[:limit]],
        }

    @app.get("/api/ev/cheapest-lt")
    def ev_cheapest(
        power: str = Query("all", pattern=EV_POWER_PATTERN),
        connector: str = Query("all", pattern=EV_CONN_PATTERN),
        city: Optional[str] = Query(None, max_length=60),
        limit: int = Query(10, ge=1, le=50),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        now = _now()
        where = ["(pc_mask & ?) != 0", "(conn_mask & ?) != 0",
                 "min_price_kwh IS NOT NULL"]
        params: list[Any] = [EV_PC_MASK[power], EV_CONN_MASK[connector]]
        city_f = fold(city) if city else None
        if city_f:
            where.append("kuro_fold(city) = ?")
            params.append(city_f)
        rows = conn.execute(
            f"SELECT * FROM ev_stations WHERE {' AND '.join(where)}", params).fetchall()
        items = []
        for r in rows:
            groups = _ev_groups(r)
            matched = _ev_match(groups, power, connector)
            ps = [g["p"] for g in matched
                  if isinstance(g.get("p"), (int, float)) and EV_PRICE_MIN <= g["p"] <= EV_PRICE_MAX]
            t_all = r["total_count"]
            if t_all > 0 and r["down_count"] == t_all:
                continue   # visos EVSE neveikia – į TOP neįtraukiama (kaip statiniame režime)
            if ps:
                items.append((min(ps), r, groups, matched))
        items.sort(key=lambda it: (it[0], it[1]["ev_key"]))
        stations = [_ev_payload(r, g, m) for _, r, g, m in items[:limit]]
        return {"power": power, "connector": connector,
                "city": city if city_f else None, "count": len(stations),
                "generated_at": freshness.to_iso(now), "stations": stations}

    @app.get("/api/ev/station/{ev_id}")
    def ev_station(ev_id: str = Path(..., max_length=40),
                   conn: sqlite3.Connection = Depends(get_db)):
        if not EV_KEY_RE.match(ev_id):
            raise HTTPException(400, "Netinkamas EV stotelės id (pvz. IBG:258).")
        row = conn.execute("SELECT * FROM ev_stations WHERE ev_key = ?", (ev_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "EV stotelė nerasta.")
        groups = _ev_groups(row)
        return _ev_payload(row, groups, groups)

    @app.get("/api/ev/stations/batch")
    def ev_batch(ids: str = Query(..., min_length=1, max_length=1500),
                 conn: sqlite3.Connection = Depends(get_db)):
        parts = list(dict.fromkeys(x.strip() for x in ids.split(",") if x.strip()))
        if not parts:
            raise HTTPException(400, "Nenurodytas nė vienas EV stotelės id.")
        if not all(EV_KEY_RE.match(x) for x in parts):
            raise HTTPException(400, "Parametras ids turi būti kableliais atskirti EV id, "
                                     "pvz. ids=IBG:258,ELD:12.")
        if len(parts) > EV_BATCH_MAX:
            raise HTTPException(400, f"Per daug stotelių: daugiausia {EV_BATCH_MAX} vienu kartu.")
        marks = ",".join("?" * len(parts))
        by_key = {r["ev_key"]: r for r in conn.execute(
            f"SELECT * FROM ev_stations WHERE ev_key IN ({marks})", parts)}
        rows = [by_key[k] for k in parts if k in by_key]
        stations = []
        for r in rows:
            groups = _ev_groups(r)
            stations.append(_ev_payload(r, groups, groups))
        return {"count": len(rows), "missing": [k for k in parts if k not in by_key],
                "stations": stations}

    @app.get("/api/ev/stats/daily")
    def ev_stats_daily(power: str = Query("ALL", pattern="^(ALL|AC|DC|HPC)$"),
                       days: int = Query(30, ge=0, le=3650),
                       conn: sqlite3.Connection = Depends(get_db)):
        now = _now()
        sql = ("SELECT date, min_price, max_price, avg_price, median_price, min_operator, "
               "min_city, max_operator, max_city, station_count, updated_at "
               "FROM ev_daily_stats WHERE power_class = ?")
        params: list[Any] = [power]
        if days > 0:
            sql += " AND date >= ?"
            params.append(db.local_date_str(now - timedelta(days=days - 1)))
        rows = conn.execute(sql + " ORDER BY date ASC", params).fetchall()
        points = [{"date": r["date"], "min": r["min_price"], "max": r["max_price"],
                   "avg": r["avg_price"], "median": r["median_price"],
                   "count": r["station_count"], "min_operator": r["min_operator"],
                   "min_city": r["min_city"], "max_operator": r["max_operator"],
                   "max_city": r["max_city"], "updated_at": r["updated_at"]} for r in rows]
        return {"power": power, "days": days, "points": points,
                "generated_at": freshness.to_iso(now)}

    @app.get("/api/status")
    def status(request: Request, conn: sqlite3.Connection = Depends(get_db)):
        stations_n = conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
        priced_n = conn.execute(
            "SELECT COUNT(DISTINCT station_id) FROM current_prices").fetchone()[0]
        by_fuel = {f: 0 for f in db.FUELS}
        for r in conn.execute("SELECT fuel, COUNT(*) AS n FROM current_prices GROUP BY fuel"):
            by_fuel[r["fuel"]] = r["n"]
        jobs = {}
        for r in conn.execute(
            "SELECT job, MAX(finished_at) AS t FROM sync_log "
            "WHERE status IN ('ok', 'partial') AND job != 'ev' GROUP BY job"):
            jobs[r["job"]] = r["t"]
        last_any = conn.execute(
            "SELECT job, status, finished_at FROM sync_log WHERE job != 'ev' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        price_times = [t for j, t in jobs.items() if j != "osm" and t]
        last_price_sync = max(price_times) if price_times else None
        runner: SyncRunner = request.app.state.runner
        sched = request.app.state.scheduler
        next_run = None
        if sched is not None:
            job = sched.get_job("sync_all")
            if job is not None and job.next_run_time is not None:
                next_run = freshness.to_iso(job.next_run_time)
        try:
            sources = run_all.configured_sources()
        except ValueError:
            sources = []
        last_sync = {"at": last_price_sync}
        last_sync.update(freshness.describe(last_price_sync, _now()) if last_price_sync
                         else {"age_minutes": None, "freshness": "stale",
                               "freshness_text": "dar nesinchronizuota"})
        return {
            "stations": stations_n,
            "stations_with_prices": priced_n,
            "prices": sum(by_fuel.values()),
            "prices_by_fuel": by_fuel,
            "last_sync": last_sync,
            "last_success_by_job": jobs,
            "last_attempt": dict(last_any) if last_any else None,
            "sources": {"stations": "osm", "prices": sources},
            "attribution": ATTRIBUTION,
            "scheduler": {"enabled": sched is not None, "next_run": next_run,
                          "running": runner.running},
            "server_time": freshness.to_iso(_now()),
            "ev": _ev_status(conn, _now()),
        }

    @app.post("/api/refresh", status_code=202)
    def refresh(request: Request,
                x_admin_token: Optional[str] = Header(None, max_length=200),
                conn: sqlite3.Connection = Depends(get_db)):
        """Rankinis atnaujinimas (paleidžiamas fone).

        * KURO_ADMIN_TOKEN nustatytas -> reikia X-Admin-Token (iš bet kurio IP);
        * nenustatytas -> leidžiama tik iš loopback (127.0.0.1 / ::1), kitaip 403;
        * 409 – jau vyksta; 429 – < 10 min. nuo ankstesnio rankinio paleidimo
          arba < 15 min. nuo paskutinės sėkmingos kainų sinchronizacijos.
        """
        token = os.environ.get("KURO_ADMIN_TOKEN")
        if token:
            if not x_admin_token or not hmac.compare_digest(
                    x_admin_token.encode(), token.encode()):
                raise HTTPException(403, "Neteisingas arba nenurodytas X-Admin-Token.")
        elif not is_loopback(request.client.host if request.client else None):
            raise HTTPException(403, "Rankinis atnaujinimas leidžiamas tik iš serverio "
                                     "kompiuterio (arba nustatykite KURO_ADMIN_TOKEN).")
        last_ok = freshness.parse_iso(conn.execute(
            "SELECT MAX(finished_at) FROM sync_log WHERE job NOT IN ('osm', 'ev') "
            "AND status IN ('ok', 'partial')").fetchone()[0])
        runner: SyncRunner = request.app.state.runner
        with refresh_lock:
            if runner.running:
                raise HTTPException(409, "Atnaujinimas jau vyksta.")
            last = runner.last_manual_mono
            if last is not None:
                left = REFRESH_COOLDOWN_S - (time.monotonic() - last)
                if left > 0:
                    raise HTTPException(
                        429, f"Rankinis atnaujinimas galimas ne dažniau kaip kas 10 min. "
                             f"Bandykite po {math.ceil(left / 60)} min.",
                        headers={"Retry-After": str(math.ceil(left))})
            if last_ok is not None:
                age = _now() - last_ok
                if timedelta(0) <= age < REFRESH_MIN_SYNC_AGE:
                    left = (REFRESH_MIN_SYNC_AGE - age).total_seconds()
                    raise HTTPException(
                        429, f"Kainos atnaujintos prieš {int(age.total_seconds() // 60)} min. "
                             f"Naujas atnaujinimas galimas po {math.ceil(left / 60)} min.",
                        headers={"Retry-After": str(math.ceil(left))})
            runner.last_manual_mono = time.monotonic()
            runner.start_background("manual")
        return {"status": "started", "detail": "Atnaujinimas paleistas fone."}

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str):
        raise HTTPException(404, "API maršrutas nerastas.")

    # ---------------- statiniai failai (po API maršrutų) ----------------
    if os.path.isdir(FRONTEND_DIR):
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True, check_dir=False),
                  name="frontend")
    else:
        log.warning("frontend/ katalogas nerastas – statiniai failai nepateikiami")

    return app


def _security_headers(resp, path: str) -> None:
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Permissions-Policy", "geolocation=(self)")
    if path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")


app = create_app()
