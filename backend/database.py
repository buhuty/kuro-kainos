"""SQLite duomenų bazės sluoksnis „Kuro Sargas“ projektui.

Naudojama tik standartinė `sqlite3` biblioteka. Visos užklausos su vartotojo
/ išoriniais duomenimis yra parametrizuotos (`?`).

Transakcijos: `upsert_station`, `upsert_price` ir geocode helperiai NEdaro
commit – kviečiantysis kodas daro `conn.commit()` (arba naudoja `with conn:`)
po partijos. `init_db` ir `log_sync` commit'ina patys.

Duomenys iš `stations` / `current_prices` niekada netrinami.
"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "data", "kuro_sargas.db")

FUELS = ("95", "98", "D", "LPG")
PRICE_EPSILON = 0.0005
EARTH_RADIUS_KM = 6371.0088

SCHEMA = """
CREATE TABLE IF NOT EXISTS stations (
    id          INTEGER PRIMARY KEY,
    osm_id      TEXT UNIQUE,
    waze_id     TEXT UNIQUE,
    name        TEXT,
    brand       TEXT,
    address     TEXT,
    city        TEXT,
    lat         REAL NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon         REAL NOT NULL CHECK (lon BETWEEN -180 AND 180),
    source      TEXT NOT NULL DEFAULT 'osm',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stations_lat_lon ON stations (lat, lon);
CREATE INDEX IF NOT EXISTS idx_stations_city    ON stations (city);
CREATE INDEX IF NOT EXISTS idx_stations_brand   ON stations (brand);

CREATE TABLE IF NOT EXISTS current_prices (
    station_id        INTEGER NOT NULL REFERENCES stations (id),
    fuel              TEXT NOT NULL CHECK (fuel IN ('95', '98', 'D', 'LPG')),
    price             REAL NOT NULL CHECK (price > 0),
    prev_price        REAL,
    updated_at_source TEXT,
    checked_at        TEXT NOT NULL,
    source            TEXT,
    PRIMARY KEY (station_id, fuel)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_prices_fuel_price   ON current_prices (fuel, price);
CREATE INDEX IF NOT EXISTS idx_prices_fuel_updated ON current_prices (fuel, updated_at_source);

CREATE TABLE IF NOT EXISTS price_history (
    id          INTEGER PRIMARY KEY,
    station_id  INTEGER NOT NULL REFERENCES stations (id),
    fuel        TEXT NOT NULL CHECK (fuel IN ('95', '98', 'D', 'LPG')),
    price       REAL NOT NULL CHECK (price > 0),
    recorded_at TEXT NOT NULL,
    source      TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_station_fuel_time
    ON price_history (station_id, fuel, recorded_at);

CREATE TABLE IF NOT EXISTS geocode_cache (
    query        TEXT PRIMARY KEY,
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    display_name TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_log (
    id             INTEGER PRIMARY KEY,
    job            TEXT NOT NULL,
    region         TEXT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    status         TEXT NOT NULL CHECK (status IN ('ok', 'error', 'partial')),
    stations_count INTEGER NOT NULL DEFAULT 0,
    prices_count   INTEGER NOT NULL DEFAULT 0,
    message        TEXT
);
CREATE INDEX IF NOT EXISTS idx_sync_log_job_started ON sync_log (job, started_at);
CREATE INDEX IF NOT EXISTS idx_sync_log_started     ON sync_log (started_at);

CREATE TABLE IF NOT EXISTS daily_stats (
    date              TEXT NOT NULL,
    fuel              TEXT NOT NULL CHECK (fuel IN ('95', '98', 'D', 'LPG')),
    min_price         REAL NOT NULL CHECK (min_price > 0),
    max_price         REAL NOT NULL CHECK (max_price > 0),
    avg_price         REAL NOT NULL CHECK (avg_price > 0),
    median_price      REAL,
    min_station_id    INTEGER REFERENCES stations (id),
    min_station_name  TEXT,
    min_city          TEXT,
    max_station_id    INTEGER REFERENCES stations (id),
    max_station_name  TEXT,
    max_city          TEXT,
    station_count     INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (date, fuel)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_daily_stats_fuel_date ON daily_stats (fuel, date);

-- 7 etapas: elektromobilių įkrovimo stotelės (AB „Via Lietuva“ OCPI, CC BY 4.0)
CREATE TABLE IF NOT EXISTS ev_stations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_key          TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    operator        TEXT NOT NULL,
    address         TEXT,
    city            TEXT,
    lat             REAL NOT NULL CHECK (lat BETWEEN 53.8 AND 56.5),
    lon             REAL NOT NULL CHECK (lon BETWEEN 20.9 AND 26.9),
    max_kw          REAL CHECK (max_kw IS NULL OR (max_kw >= 0 AND max_kw <= 1000)),
    power_class     TEXT NOT NULL CHECK (power_class IN ('AC','DC','HPC')),
    pc_mask         INTEGER NOT NULL DEFAULT 0 CHECK (pc_mask BETWEEN 0 AND 7),
    conn_mask       INTEGER NOT NULL DEFAULT 0 CHECK (conn_mask BETWEEN 0 AND 15),
    connectors_json TEXT NOT NULL,
    min_price_kwh   REAL CHECK (min_price_kwh IS NULL OR (min_price_kwh >= 0 AND min_price_kwh <= 2.5)),
    min_ac_price    REAL CHECK (min_ac_price  IS NULL OR (min_ac_price  >= 0 AND min_ac_price  <= 2.5)),
    min_dc_price    REAL CHECK (min_dc_price  IS NULL OR (min_dc_price  >= 0 AND min_dc_price  <= 2.5)),
    min_hpc_price   REAL CHECK (min_hpc_price IS NULL OR (min_hpc_price >= 0 AND min_hpc_price <= 2.5)),
    has_extra_fee   INTEGER NOT NULL DEFAULT 0 CHECK (has_extra_fee IN (0,1)),
    fee_note        TEXT,
    available_count INTEGER NOT NULL DEFAULT 0 CHECK (available_count >= 0),
    total_count     INTEGER NOT NULL DEFAULT 0 CHECK (total_count >= 0),
    down_count      INTEGER NOT NULL DEFAULT 0,
    unknown_count   INTEGER NOT NULL DEFAULT 0,
    updated_at_source TEXT,
    checked_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ev_stations_latlon ON ev_stations (lat, lon);
CREATE INDEX IF NOT EXISTS idx_ev_stations_city   ON ev_stations (city);
CREATE INDEX IF NOT EXISTS idx_ev_stations_pclass ON ev_stations (power_class);
CREATE INDEX IF NOT EXISTS idx_ev_stations_price  ON ev_stations (min_price_kwh);
CREATE INDEX IF NOT EXISTS idx_ev_stations_checked ON ev_stations (checked_at);

CREATE TABLE IF NOT EXISTS ev_daily_stats (
    date          TEXT NOT NULL,
    power_class   TEXT NOT NULL CHECK (power_class IN ('ALL','AC','DC','HPC')),
    min_price     REAL NOT NULL CHECK (min_price  >= 0.05 AND min_price  <= 2.5),
    max_price     REAL NOT NULL CHECK (max_price  >= 0.05 AND max_price  <= 2.5),
    avg_price     REAL NOT NULL CHECK (avg_price  >= 0.05 AND avg_price  <= 2.5),
    median_price  REAL CHECK (median_price IS NULL OR (median_price >= 0.05 AND median_price <= 2.5)),
    min_operator  TEXT, min_city TEXT, max_operator TEXT, max_city TEXT,
    station_count INTEGER NOT NULL DEFAULT 0 CHECK (station_count >= 0),
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (date, power_class)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_ev_daily_stats_class_date ON ev_daily_stats (power_class, date);
"""


# --------------------------------------------------------------------------
# Bendri helperiai
# --------------------------------------------------------------------------
def utcnow_iso() -> str:
    """Dabartinis UTC laikas ISO8601 formatu, pvz. '2026-12-16T08:00:00Z'."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_db_path() -> str:
    return os.environ.get("KURO_DB_PATH") or DEFAULT_DB_PATH


def get_connection(path: Optional[str] = None) -> sqlite3.Connection:
    """Atidaro SQLite ryšį su WAL, foreign keys ir busy_timeout."""
    path = path or get_db_path()
    is_uri = path.startswith("file:")
    if path != ":memory:" and not is_uri:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=5.0, uri=is_uri)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Sukuria lenteles ir indeksus (idempotentiška)."""
    conn.executescript(SCHEMA)
    conn.commit()


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Didžiojo apskritimo atstumas kilometrais."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def bounding_box(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lon, max_lon) kvadratas aplink tašką."""
    dlat = radius_km / 111.32
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    dlon = radius_km / (111.32 * cos_lat)
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


# --------------------------------------------------------------------------
# Degalinės
# --------------------------------------------------------------------------
_UPSERT_STATION_SQL = """
    INSERT INTO stations (osm_id, waze_id, name, brand, address, city,
                          lat, lon, source, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT({col}) DO UPDATE SET
        waze_id    = COALESCE(excluded.waze_id, stations.waze_id),
        name       = COALESCE(excluded.name, stations.name),
        brand      = COALESCE(excluded.brand, stations.brand),
        address    = COALESCE(excluded.address, stations.address),
        city       = COALESCE(excluded.city, stations.city),
        lat        = excluded.lat,
        lon        = excluded.lon,
        updated_at = excluded.updated_at
    RETURNING id
"""
# Konflikto stulpelis parenkamas tik iš šių fiksuotų reikšmių (ne vartotojo duomenys).
_UPSERT_BY = {
    "osm_id": _UPSERT_STATION_SQL.format(col="osm_id"),
    "waze_id": _UPSERT_STATION_SQL.format(col="waze_id"),
}


def upsert_station(
    conn: sqlite3.Connection,
    osm_id: Optional[str],
    name: Optional[str],
    brand: Optional[str],
    address: Optional[str],
    city: Optional[str],
    lat: float,
    lon: float,
    source: str = "osm",
    waze_id: Optional[str] = None,
) -> int:
    """Įterpia arba atnaujina degalinę; grąžina stations.id.

    Konfliktas sprendžiamas pagal osm_id (arba waze_id, jei osm_id nėra).
    None reikšmės neperrašo esamų laukų (COALESCE); created_at ir source nekinta.
    """
    if osm_id is None and waze_id is None:
        raise ValueError("Reikia osm_id arba waze_id")
    now = utcnow_iso()
    sql = _UPSERT_BY["osm_id" if osm_id is not None else "waze_id"]
    params = (osm_id, waze_id, name, brand, address, city,
              float(lat), float(lon), source, now, now)
    try:
        row = conn.execute(sql, params).fetchone()
    except sqlite3.IntegrityError:
        # waze_id jau priskirtas kitai degalinei – išsaugom be jo.
        if waze_id is None or osm_id is None:
            raise
        return upsert_station(conn, osm_id, name, brand, address, city,
                              lat, lon, source, None)
    return int(row[0])


def set_station_waze_id(conn: sqlite3.Connection, station_id: int, waze_id: str) -> bool:
    """Priskiria waze_id degalinei, jei ji dar neturi waze_id ir jis nenaudojamas kitur.

    Esamas waze_id neperrašomas. True, jei pavyko.
    """
    try:
        cur = conn.execute(
            "UPDATE stations SET waze_id = ?, updated_at = ? WHERE id = ? AND waze_id IS NULL",
            (waze_id, utcnow_iso(), station_id),
        )
        return cur.rowcount > 0
    except sqlite3.IntegrityError:
        return False


def find_stations_within(
    conn: sqlite3.Connection, lat: float, lon: float, radius_km: float
) -> list[tuple[sqlite3.Row, float]]:
    """Degalinės spindulyje: bbox per (lat, lon) indeksą + haversine Python'e.

    Grąžina [(row, distance_km), ...] surikiuotą pagal atstumą.
    """
    min_lat, max_lat, min_lon, max_lon = bounding_box(lat, lon, radius_km)
    rows = conn.execute(
        "SELECT * FROM stations WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
        (min_lat, max_lat, min_lon, max_lon),
    ).fetchall()
    result = []
    for r in rows:
        d = haversine_km(lat, lon, r["lat"], r["lon"])
        if d <= radius_km:
            result.append((r, d))
    result.sort(key=lambda x: x[1])
    return result


def find_nearest_station(
    conn: sqlite3.Connection, lat: float, lon: float, max_m: float = 150
) -> Optional[sqlite3.Row]:
    """Artimiausia degalinė per max_m metrų arba None."""
    found = find_stations_within(conn, lat, lon, max_m / 1000.0)
    return found[0][0] if found else None


# --------------------------------------------------------------------------
# Kainos
# --------------------------------------------------------------------------
SOURCE_TIME_MAX_FUTURE = timedelta(minutes=10)
SOURCE_TIME_MIN_YEAR = 2000
_ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"


def normalize_source_time(value: Optional[str], now: Optional[str] = None) -> Optional[str]:
    """Šaltinio laiko sanity: netinkamas / < 2000 m. -> None; > now+10 min -> now."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.strptime(value, _ISO_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if dt.year < SOURCE_TIME_MIN_YEAR:
        return None
    now = now or utcnow_iso()
    try:
        now_dt = datetime.strptime(now, _ISO_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        now_dt = datetime.now(timezone.utc)
    if dt > now_dt + SOURCE_TIME_MAX_FUTURE:
        return now_dt.strftime(_ISO_FMT)
    return value


def upsert_price(
    conn: sqlite3.Connection,
    station_id: int,
    fuel: str,
    price: float,
    updated_at_source: Optional[str],
    source: Optional[str],
) -> str:
    """Atnaujina gyvą kainą ir archyvuoja pokyčius.

    Grąžina 'new' | 'changed' | 'unchanged' | 'stale'.
    price_history papildoma tik esant 'new' arba 'changed'.
    'stale' – pateikta kita kaina, bet jos šaltinio laikas SENESNIS nei esamos:
    nieko neįrašoma (sena kaina neperrašo naujesnės).
    updated_at_source normalizuojamas: ateities laikas (> now+10 min) -> now,
    netinkamas ar < 2000 m. -> None. None neištrina esamo laiko (COALESCE).
    """
    if fuel not in FUELS:
        raise ValueError(f"Nežinoma kuro rūšis: {fuel!r}")
    if isinstance(price, bool):
        raise ValueError(f"Netinkama kaina: {price!r}")
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ValueError(f"Netinkama kaina: {price!r}") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError(f"Netinkama kaina: {price!r}")
    now = utcnow_iso()
    updated_at_source = normalize_source_time(updated_at_source, now)
    recorded_at = updated_at_source or now

    existing = conn.execute(
        "SELECT price, updated_at_source FROM current_prices WHERE station_id = ? AND fuel = ?",
        (station_id, fuel),
    ).fetchone()

    if existing is None:
        conn.execute(
            """INSERT INTO current_prices
                   (station_id, fuel, price, prev_price, updated_at_source, checked_at, source)
               VALUES (?, ?, ?, NULL, ?, ?, ?)""",
            (station_id, fuel, price, updated_at_source, now, source),
        )
        _add_history(conn, station_id, fuel, price, recorded_at, source)
        return "new"

    old_price = existing["price"]
    old_time = existing["updated_at_source"]
    if abs(old_price - price) > PRICE_EPSILON:
        if updated_at_source is not None and old_time is not None and updated_at_source < old_time:
            return "stale"
        conn.execute(
            """UPDATE current_prices
                  SET prev_price = ?, price = ?,
                      updated_at_source = COALESCE(?, updated_at_source),
                      checked_at = ?, source = ?
                WHERE station_id = ? AND fuel = ?""",
            (old_price, price, updated_at_source, now, source, station_id, fuel),
        )
        _add_history(conn, station_id, fuel, price, recorded_at, source)
        return "changed"

    # Kaina nepasikeitė – checked_at, source ir (jei naujesnis) updated_at_source.
    conn.execute(
        """UPDATE current_prices
              SET checked_at = :now,
                  source = COALESCE(:source, source),
                  updated_at_source = CASE
                      WHEN :src IS NOT NULL
                       AND (updated_at_source IS NULL OR :src > updated_at_source)
                      THEN :src ELSE updated_at_source END
            WHERE station_id = :sid AND fuel = :fuel""",
        {"src": updated_at_source, "now": now, "source": source,
         "sid": station_id, "fuel": fuel},
    )
    return "unchanged"


def _add_history(conn, station_id, fuel, price, recorded_at, source) -> None:
    conn.execute(
        "INSERT INTO price_history (station_id, fuel, price, recorded_at, source) "
        "VALUES (?, ?, ?, ?, ?)",
        (station_id, fuel, price, recorded_at, source),
    )


# --------------------------------------------------------------------------
# Geocode talpykla
# --------------------------------------------------------------------------
def normalize_query(q: str) -> str:
    return " ".join((q or "").strip().lower().split())


def get_geocode_cache(conn: sqlite3.Connection, query: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM geocode_cache WHERE query = ?", (normalize_query(query),)
    ).fetchone()


def set_geocode_cache(
    conn: sqlite3.Connection, query: str, lat: float, lon: float, display_name: Optional[str]
) -> None:
    conn.execute(
        """INSERT INTO geocode_cache (query, lat, lon, display_name, created_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(query) DO UPDATE SET
               lat = excluded.lat, lon = excluded.lon,
               display_name = excluded.display_name, created_at = excluded.created_at""",
        (normalize_query(query), float(lat), float(lon), display_name, utcnow_iso()),
    )


# --------------------------------------------------------------------------
# Sinchronizavimo žurnalas
# --------------------------------------------------------------------------
def log_sync(
    conn: sqlite3.Connection,
    job: str,
    region: Optional[str],
    started_at: str,
    status: str,
    stations_count: int = 0,
    prices_count: int = 0,
    message: Optional[str] = None,
) -> int:
    """Įrašo sinchronizavimo rezultatą (commit'ina). Grąžina sync_log.id."""
    if status not in ("ok", "error", "partial"):
        raise ValueError(f"Netinkamas statusas: {status!r}")
    cur = conn.execute(
        """INSERT INTO sync_log (job, region, started_at, finished_at, status,
                                 stations_count, prices_count, message)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (job, region, started_at, utcnow_iso(), status,
         int(stations_count or 0), int(prices_count or 0),
         (message or "")[:2000] or None),
    )
    conn.commit()
    return int(cur.lastrowid)


__all__ = [
    "DEFAULT_DB_PATH", "FUELS", "PRICE_EPSILON",
    "utcnow_iso", "get_db_path", "get_connection", "init_db",
    "haversine_km", "bounding_box",
    "upsert_station", "set_station_waze_id", "find_stations_within", "find_nearest_station",
    "upsert_price", "normalize_source_time", "normalize_query", "get_geocode_cache", "set_geocode_cache",
    "log_sync",
]


def safe_log_sync(conn: sqlite3.Connection, *args, **kwargs) -> Optional[int]:
    """`log_sync`, kuris niekada nekelia sqlite3 klaidos (žurnalas neturi nulaužti surinkimo)."""
    import logging

    try:
        return log_sync(conn, *args, **kwargs)
    except sqlite3.Error as exc:
        logging.getLogger(__name__).error("Nepavyko įrašyti sync_log: %s", exc)
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return None


# --------------------------------------------------------------------------
# Kasdienė Lietuvos statistika ir senos detalios istorijos valymas
# --------------------------------------------------------------------------
# Tikėtinos kainos (EUR/l) – suderinta su frontend PRICE_MIN/PRICE_MAX (static_engine.js).
STATS_MIN_PRICE = 0.3
STATS_MAX_PRICE = 5.0
DEFAULT_HISTORY_KEEP_DAYS = 90


def local_date_str(now: Optional[datetime] = None) -> str:
    """Lietuvos (Europe/Vilnius) kalendorinė diena YYYY-MM-DD (fallback – UTC)."""
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo("Europe/Vilnius"))
    except Exception:  # noqa: BLE001
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d")


def compute_daily_snapshot(
    conn: sqlite3.Connection,
    now: Optional[datetime] = None,
    max_age_days: int = 3,
) -> dict[str, dict]:
    """Suskaičiuoja šios dienos min / max / vidurkį / medianą kiekvienai kuro rūšiai.

    Imamos tik šviežios kainos (<= max_age_days), kad pasenusios degalinės neiškreiptų
    Lietuvos dienos minimumo/maksimumo. Grąžina {fuel: {...}}.
    """
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    cutoff = (now_dt - timedelta(days=max_age_days)).strftime(_ISO_FMT)
    day = local_date_str(now_dt)
    now_iso = now_dt.strftime(_ISO_FMT)
    out: dict[str, dict] = {}

    for fuel in FUELS:
        rows = conn.execute(
            """SELECT cp.station_id, cp.price, cp.updated_at_source,
                      COALESCE(NULLIF(TRIM(s.brand), ''), NULLIF(TRIM(s.name), ''), 'Degalinė') AS sname,
                      s.city
                 FROM current_prices cp
                 JOIN stations s ON s.id = cp.station_id
                WHERE cp.fuel = ?
                  AND cp.price >= ? AND cp.price <= ?
                  AND cp.updated_at_source IS NOT NULL
                  AND cp.updated_at_source >= ?
                ORDER BY cp.price ASC, cp.updated_at_source DESC, cp.station_id ASC""",
            (fuel, STATS_MIN_PRICE, STATS_MAX_PRICE, cutoff),
        ).fetchall()
        if not rows:
            continue
        prices = [float(r["price"]) for r in rows if math.isfinite(float(r["price"]))]
        if not prices:
            continue
        n = len(prices)
        mid = n // 2
        median_p = prices[mid] if n % 2 == 1 else (prices[mid - 1] + prices[mid]) / 2.0
        avg_p = sum(prices) / n
        lo = rows[0]
        hi = rows[-1]
        out[fuel] = {
            "date": day,
            "fuel": fuel,
            "min_price": round(float(lo["price"]), 3),
            "max_price": round(float(hi["price"]), 3),
            "avg_price": round(avg_p, 3),
            "median_price": round(median_p, 3),
            "min_station_id": int(lo["station_id"]),
            "min_station_name": str(lo["sname"])[:120],
            "min_city": (str(lo["city"]).strip()[:80] or None) if lo["city"] else None,
            "max_station_id": int(hi["station_id"]),
            "max_station_name": str(hi["sname"])[:120],
            "max_city": (str(hi["city"]).strip()[:80] or None) if hi["city"] else None,
            "station_count": n,
            "updated_at": now_iso,
        }
    return out


def record_daily_stats(
    conn: sqlite3.Connection,
    now: Optional[datetime] = None,
    max_age_days: int = 3,
    commit: bool = True,
) -> dict[str, dict]:
    """Išsaugo / atnaujina šios dienos LT statistiką lentelėje `daily_stats`.

    Per dieną vykstant keliems sinchronizavimams išsaugo tikrąjį dienos minimumą
    (mažiausią matytą kainą) ir tikrąjį dienos maksimumą (didžiausią matytą kainą).
    """
    snap = compute_daily_snapshot(conn, now=now, max_age_days=max_age_days)
    for item in snap.values():
        conn.execute(
            """INSERT INTO daily_stats (
                   date, fuel, min_price, max_price, avg_price, median_price,
                   min_station_id, min_station_name, min_city,
                   max_station_id, max_station_name, max_city,
                   station_count, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(date, fuel) DO UPDATE SET
                   min_station_id   = CASE WHEN excluded.min_price < daily_stats.min_price
                                           THEN excluded.min_station_id ELSE daily_stats.min_station_id END,
                   min_station_name = CASE WHEN excluded.min_price < daily_stats.min_price
                                           THEN excluded.min_station_name ELSE daily_stats.min_station_name END,
                   min_city         = CASE WHEN excluded.min_price < daily_stats.min_price
                                           THEN excluded.min_city ELSE daily_stats.min_city END,
                   min_price        = MIN(daily_stats.min_price, excluded.min_price),
                   max_station_id   = CASE WHEN excluded.max_price > daily_stats.max_price
                                           THEN excluded.max_station_id ELSE daily_stats.max_station_id END,
                   max_station_name = CASE WHEN excluded.max_price > daily_stats.max_price
                                           THEN excluded.max_station_name ELSE daily_stats.max_station_name END,
                   max_city         = CASE WHEN excluded.max_price > daily_stats.max_price
                                           THEN excluded.max_city ELSE daily_stats.max_city END,
                   max_price        = MAX(daily_stats.max_price, excluded.max_price),
                   avg_price        = excluded.avg_price,
                   median_price     = excluded.median_price,
                   station_count    = excluded.station_count,
                   updated_at       = excluded.updated_at""",
            (
                item["date"], item["fuel"], item["min_price"], item["max_price"],
                item["avg_price"], item["median_price"],
                item["min_station_id"], item["min_station_name"], item["min_city"],
                item["max_station_id"], item["max_station_name"], item["max_city"],
                item["station_count"], item["updated_at"],
            ),
        )
    if commit and snap:
        conn.commit()
    return snap


__all__.extend([
    "safe_log_sync", "local_date_str", "compute_daily_snapshot",
    "record_daily_stats",
])


# --------------------------------------------------------------------------
# EV kasdienė statistika (ev_daily_stats) – bendras upsert (sync ir seed)
# --------------------------------------------------------------------------
EV_PRICE_MIN, EV_PRICE_MAX = 0.05, 2.5
EV_CLASSES = ("ALL", "AC", "DC", "HPC")

_EV_STATS_UPSERT_SQL = """INSERT INTO ev_daily_stats (
        date, power_class, min_price, max_price, avg_price, median_price,
        min_operator, min_city, max_operator, max_city, station_count, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(date, power_class) DO UPDATE SET
        min_operator = CASE WHEN excluded.min_price < ev_daily_stats.min_price
                            THEN excluded.min_operator ELSE ev_daily_stats.min_operator END,
        min_city     = CASE WHEN excluded.min_price < ev_daily_stats.min_price
                            THEN excluded.min_city ELSE ev_daily_stats.min_city END,
        min_price    = MIN(ev_daily_stats.min_price, excluded.min_price),
        max_operator = CASE WHEN excluded.max_price > ev_daily_stats.max_price
                            THEN excluded.max_operator ELSE ev_daily_stats.max_operator END,
        max_city     = CASE WHEN excluded.max_price > ev_daily_stats.max_price
                            THEN excluded.max_city ELSE ev_daily_stats.max_city END,
        max_price    = MAX(ev_daily_stats.max_price, excluded.max_price),
        avg_price    = excluded.avg_price,
        median_price = excluded.median_price,
        station_count = excluded.station_count,
        updated_at   = excluded.updated_at"""


def upsert_ev_daily_stat(conn: sqlite3.Connection, date: str, power_class: str, item: dict) -> None:
    """Dienos eilutė: min/max sujungiami (su ekstremumo operatoriumi/miestu), kita – naujausio snapshot.
    Be commit – kviečiantysis commit'ina."""
    conn.execute(_EV_STATS_UPSERT_SQL, (
        date, power_class, item["min_price"], item["max_price"], item["avg_price"],
        item.get("median_price"), item.get("min_operator"), item.get("min_city"),
        item.get("max_operator"), item.get("max_city"),
        int(item.get("station_count") or 0), item["updated_at"]))
