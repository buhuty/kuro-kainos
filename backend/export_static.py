"""Statinis duomenų eksportuotojas (0 € HTTPS režimas: GitHub Pages / Vercel).

Iš SQLite DB (pasirinktinai po `run_all.sync_all()`) sugeneruoja:
  * `latest.json`  – visos LT degalinės + paskutinės kainos + ~65 miestų sąrašas;
  * `history.json` – N d. kainų pokyčių archyvas (+ paskutinis įrašas prieš langą).

CLI:
    python -m backend.export_static --out frontend/data [--db PATH] [--sync]
        [--seed-from URL_ARBA_KATALOGAS] [--history-days 30] [--min-priced 100]
        [--allow-clean-start]

`--seed-from` (GitHub Actions pradeda nuo tuščios DB): prieš sync atkuria iš
ankstesnio eksporto stotis SU TAIS PAČIAIS `id` (telefone „Mano degalinės“ ★
saugo id), paskutines kainas (su šaltinio laiku – naujas ENA importas teisingai
užpildo prev_price, o nepasikeitusi kaina istorijos nedubliuoja), N d. istoriją
ir paskutinių sėkmingų sinchronizacijų laikus (kad OSM būtų siunčiamas tik kas 7 d.).

Seed klaidos:
  * latest.json nerastas (HTTP 404 / failo nėra) – pirmas paleidimas: warning,
    švarus startas; history.json 404 – atkuriamos tik kainos;
  * BET KOKIA kita klaida (5xx, timeout, blogas/per gilus JSON, kita schema, per
    didelis failas, neleistinas URL) latest.json ARBA history.json -> exit 4,
    failai NErašomi (kitaip 30 d. istorija būtų tyliai prarasta). `--allow-clean-start`
    leidžia vis tiek startuoti švariai.
Seed URL: tik https:// (http:// – tik localhost / privatūs IP); galutinis URL po
peradresavimų tikrinamas taip pat.

Išėjimo kodai:
  0 – failai įrašyti (taip pat kai sync nepavyko, bet seed duomenys tinkami –
      tada `sync_ok:false`);
  1 – netikėta klaida; 2 – blogi argumentai;
  3 – per mažai stočių su kainomis (failai NErašomi, nepublikuoti);
  4 – seed nepavyko ne dėl 404 (failai NErašomi, nepublikuoti).

EV (7 etapas): papildomi `ev.json` ir `ev_stats.json` (lazy, atskiri failai). EV seed
(`<src>/ev.json`, `<src>/ev_stats.json`): 404 = pirmas startas; kita klaida -> EV failai
nepavyksta po 3 bandymų -> ev.json publikuojamas tik jei EV sync pavyko (ev_history_restored=false),
kitaip EV failai NErašomi (degalai publikuojami toliau, exit kodas nesikeičia). EV sync nepavyko, bet seed
yra -> eksportuojami paskutiniai geri duomenys su `ev_sync_ok:false`; nei sync, nei seed ->
`ev.json` NErašomas.
"""
from __future__ import annotations

import argparse
import gzip
import ipaddress
import json
import logging
import math
import os
import re
import sqlite3
import sys
import tempfile
import urllib.parse
from datetime import datetime, timedelta
from typing import Any, Optional

from backend import database as db
from backend import freshness
from backend import prices as prices_q
from backend.scrapers import ev_vialietuva, geo, http_util, run_all

log = logging.getLogger("kuro_sargas.export")

SCHEMA_VERSION = 1
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "frontend", "data")
DEFAULT_HISTORY_DAYS = 30
DEFAULT_MIN_PRICED = 100
MAX_SEED_BYTES = 10 * 1024 * 1024
MAX_SEED_STATIONS = 20000
MAX_PRICE = 1000.0
# Tikėtinos kainos statistikai (suderinta su frontend PRICE_MIN/PRICE_MAX).
STATS_MIN_PRICE = db.STATS_MIN_PRICE
STATS_MAX_PRICE = db.STATS_MAX_PRICE
SEED_TIMEOUT_S = 30.0
SEED_SOURCE = "seed"
SEED_RETRIES = 3
SEED_MAX_FUTURE = timedelta(hours=1)
EXIT_OK, EXIT_ERROR, EXIT_TOO_LITTLE, EXIT_SEED_FAILED = 0, 1, 3, 4
ATTRIBUTION = {
    "stations": "© OpenStreetMap contributors (ODbL)",
    "prices": "Lietuvos energetikos agentūra – degalukainos.ena.lt",
}


class SeedError(Exception):
    """`not_found=True` – failo nėra (404); tik tada leistinas švarus startas."""

    def __init__(self, message: str, not_found: bool = False):
        super().__init__(message)
        self.not_found = not_found


# --------------------------------------------------------------------------
# Pagalbinės
# --------------------------------------------------------------------------
def _fold(s: Optional[str]) -> str:
    return " ".join(geo.strip_diacritics(s or "").casefold().split())


def _safe_float(v: Any) -> Optional[float]:
    """Skaičius -> baigtinis float arba None (bool, ne skaičius, inf/nan, per didelis int)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        v = float(v)
    except (OverflowError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _valid_price(v: Any) -> Optional[float]:
    v = _safe_float(v)
    return v if v is not None and 0 < v < MAX_PRICE else None


def _valid_coord(v: Any, lim: float) -> Optional[float]:
    v = _safe_float(v)
    return v if v is not None and -lim <= v <= lim else None


def _seed_time(v: Any, now: datetime) -> Optional[str]:
    """Seed laikas: tinkamas ISO ir ne iš ateities (> now + 1 val.), kitaip None."""
    dt = freshness.parse_iso(v)
    if dt is None or dt > now + SEED_MAX_FUTURE:
        return None
    return v


def _str(v: Any, n: int = 200) -> Optional[str]:
    return v.strip()[:n] or None if isinstance(v, str) else None


def station_key(row: sqlite3.Row) -> str:
    """Stabilus raktas: osm_id („node/123“, „way/5“, „ena/<hash>“) arba „waze:<id>“."""
    if row["osm_id"]:
        return row["osm_id"]
    return f"waze:{row['waze_id']}"


def _source_for_key(key: str) -> str:
    if key.startswith("waze:"):
        return "waze"
    if key.startswith("ena/"):
        return "ena"
    return "osm"


def last_successful_sync(conn: sqlite3.Connection) -> Optional[str]:
    """Paskutinė sėkminga KAINŲ sinchronizacija (įsk. iš seed atkurtą)."""
    return conn.execute(
        "SELECT MAX(finished_at) FROM sync_log WHERE job NOT IN ('osm', 'ev') "
        "AND status IN ('ok', 'partial')").fetchone()[0]


def last_osm_sync(conn: sqlite3.Connection) -> Optional[str]:
    return conn.execute(
        "SELECT MAX(finished_at) FROM sync_log WHERE job = 'osm' "
        "AND status IN ('ok', 'partial')").fetchone()[0]


def last_price_attempt_ok(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT status FROM sync_log WHERE job NOT IN ('osm', 'ev', ?) "
        "ORDER BY id DESC LIMIT 1", (SEED_SOURCE,)).fetchone()
    return row is not None and row["status"] in ("ok", "partial")


def count_priced(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(DISTINCT station_id) FROM current_prices "
        "WHERE price > 0 AND price < ?", (MAX_PRICE,)).fetchone()[0]


# --------------------------------------------------------------------------
# Eksportas
# --------------------------------------------------------------------------
def _price_compact(row: sqlite3.Row) -> Optional[dict]:
    """Ta pati logika kaip API (freshness.price_object): updated_at = šaltinio
    laikas, kitaip paskutinis istorijos įrašas, kitaip null (NE checked_at)."""
    obj = freshness.price_object(row)
    if obj is None or obj["price"] >= MAX_PRICE:
        return None
    return {"price": obj["price"], "prev_price": obj["prev_price"],
            "price_diff": obj["price_diff"], "updated_at": obj["updated_at"]}


def build_latest(conn: sqlite3.Connection, now: datetime, sync_ok: bool) -> dict:
    prices: dict[int, dict] = {}
    for r in prices_q.current_price_rows(conn):
        prices.setdefault(r["station_id"], {})[r["fuel"]] = _price_compact(r)
    stations = []
    city_counts: dict[str, int] = {}
    for r in conn.execute("SELECT * FROM stations ORDER BY id"):
        p = prices.get(r["id"], {})
        stations.append({
            "id": r["id"], "key": station_key(r), "name": r["name"], "brand": r["brand"],
            "address": r["address"], "city": r["city"],
            "lat": round(r["lat"], 5), "lon": round(r["lon"], 5),
            "prices": {f: p.get(f) for f in db.FUELS},
        })
        if r["city"]:
            k = _fold(r["city"])
            city_counts[k] = city_counts.get(k, 0) + 1
    cities = [{"name": name, "lat": round(lat, 4), "lon": round(lon, 4),
               "station_count": city_counts.get(_fold(name), 0)}
              for name, lat, lon in geo.LT_CITIES]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": freshness.to_iso(now),
        "last_successful_sync": last_successful_sync(conn),
        "last_osm_sync": last_osm_sync(conn),
        "sync_ok": bool(sync_ok),
        "attribution": ATTRIBUTION,
        "cities": cities,
        "stations": stations,
    }


def build_history(conn: sqlite3.Connection, now: datetime, days: int) -> dict:
    """{station_id: {fuel: [[t, price], ...]}} – lango įrašai + paskutinis prieš langą."""
    since = freshness.to_iso(now - timedelta(days=days))
    out: dict[str, dict[str, list]] = {}

    def add(sid: int, fuel: str, t: str, price: float) -> None:
        series = out.setdefault(str(sid), {}).setdefault(fuel, [])
        point = [t, round(price, 3)]
        if not series or series[-1] != point:  # jokių dublikatų
            series.append(point)

    rows = conn.execute(
        """SELECT station_id, fuel, recorded_at, price FROM (
               SELECT ph.*, ROW_NUMBER() OVER (
                   PARTITION BY station_id, fuel ORDER BY recorded_at DESC, id DESC) AS rn
               FROM price_history ph WHERE recorded_at < ?)
           WHERE rn = 1
           UNION ALL
           SELECT station_id, fuel, recorded_at, price FROM price_history
           WHERE recorded_at >= ?
           ORDER BY station_id, fuel, recorded_at""", (since, since))
    for r in rows:
        if freshness.parse_iso(r["recorded_at"]) is None or _valid_price(r["price"]) is None:
            continue
        add(r["station_id"], r["fuel"], r["recorded_at"], r["price"])
    return {"schema_version": SCHEMA_VERSION, "generated_at": freshness.to_iso(now),
            "days": days, "stations": out}


def build_stats(conn: sqlite3.Connection, now: datetime) -> dict:
    """Kasdienės LT kainų statistikos eksportas (`stats.json`, kompaktiškas formatas)."""
    fuels: dict[str, list[dict]] = {f: [] for f in db.FUELS}
    rows = conn.execute(
        """SELECT date, fuel, min_price, max_price, avg_price, median_price,
                  min_station_name, min_city, max_station_name, max_city,
                  station_count, updated_at
             FROM daily_stats
            ORDER BY fuel, date ASC"""
    )
    for r in rows:
        f = r["fuel"]
        if f not in fuels:
            continue
        min_p = _valid_price(r["min_price"])
        max_p = _valid_price(r["max_price"])
        avg_p = _valid_price(r["avg_price"])
        if min_p is None or max_p is None or avg_p is None:
            continue
        med_p = _valid_price(r["median_price"])
        fuels[f].append({
            "d": r["date"],
            "min": round(min_p, 3),
            "max": round(max_p, 3),
            "avg": round(avg_p, 3),
            "med": round(med_p, 3) if med_p is not None else None,
            "n": int(r["station_count"] or 0),
            "min_s": _str(r["min_station_name"], 120),
            "min_c": _str(r["min_city"], 80),
            "max_s": _str(r["max_station_name"], 120),
            "max_c": _str(r["max_city"], 80),
            "u": r["updated_at"],
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": freshness.to_iso(now),
        "fuels": fuels,
    }


def dumps(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _write_tmp(directory: str, name: str, data: bytes) -> str:
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp


def write_files_atomic(out_dir: str, files: dict[str, bytes]) -> dict[str, dict]:
    """Visi failai pirma į tmp, tada os.replace (atominis kiekvienam failui).
    history.json pakeičiamas pirmas, latest.json – paskutinis."""
    os.makedirs(out_dir, exist_ok=True)
    tmps = {}
    try:
        for name, data in files.items():
            tmps[name] = _write_tmp(out_dir, name, data)
    except BaseException:
        for t in tmps.values():
            try:
                os.unlink(t)
            except OSError:
                pass
        raise
    sizes = {}
    for name in sorted(tmps, key=lambda n: n == "latest.json"):
        os.replace(tmps[name], os.path.join(out_dir, name))
        data = files[name]
        sizes[name] = {"bytes": len(data), "gzip_bytes": len(gzip.compress(data, 9))}
    return sizes


# --------------------------------------------------------------------------
# Seed (ankstesnio eksporto atkūrimas)
# --------------------------------------------------------------------------
def _is_url(src: str) -> bool:
    return "://" in src[:16]


def seed_url_allowed(url: str) -> bool:
    """https:// – visada; http:// – tik localhost / loopback / privatūs IP."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if not host:
        return False
    if parts.scheme == "https":
        return True
    if parts.scheme != "http":
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def _load_one(src: str, name: str) -> Any:
    """Vienas seed failas. SeedError(not_found=True) – tik 404 / failo nėra."""
    if _is_url(src):
        base = src.rstrip("/")
        if base.lower().endswith(".json"):
            base = base.rsplit("/", 1)[0]
        url = f"{base}/{name}"
        if not seed_url_allowed(url):
            raise SeedError(f"{url}: neleistinas seed URL (tik https://; http:// – tik "
                            "localhost / privatūs IP)")
        try:
            return http_util.fetch_json(url, timeout=SEED_TIMEOUT_S, retries=SEED_RETRIES,
                                        max_bytes=MAX_SEED_BYTES, url_check=seed_url_allowed,
                                        headers={"Cache-Control": "no-cache"})
        except http_util.HttpError as exc:
            raise SeedError(f"{url}: {exc}", not_found=exc.status == 404) from None
    directory = os.path.dirname(src) if src.lower().endswith(".json") else src
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        raise SeedError(f"{path}: failo nėra", not_found=not os.path.exists(path))
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_SEED_BYTES + 1)
        if len(raw) > MAX_SEED_BYTES:
            raise SeedError(f"{path}: per didelis failas (> {MAX_SEED_BYTES} B)")
        return json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise SeedError(f"{path}: {type(exc).__name__}: {str(exc)[:200]}") from None


def _check_schema(doc: Any, name: str) -> None:
    if not isinstance(doc, dict):
        raise SeedError(f"{name}: ne JSON objektas")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise SeedError(f"{name}: nepalaikoma schema_version={doc.get('schema_version')!r}")


def load_seed(src: str) -> tuple[dict, Optional[dict]]:
    """(latest, history|None).

    latest.json bet kokia klaida -> SeedError (not_found tik 404 / failo nėra);
    history.json 404 -> None (warning); kita history klaida -> SeedError.
    """
    latest = _load_one(src, "latest.json")
    _check_schema(latest, "latest.json")
    if not isinstance(latest.get("stations"), list):
        raise SeedError("latest.json: nėra stations sąrašo")
    if len(latest["stations"]) > MAX_SEED_STATIONS:
        raise SeedError("latest.json: per daug stočių")
    try:
        history = _load_one(src, "history.json")
    except SeedError as exc:
        if not exc.not_found:
            raise
        log.warning("Seed history.json nerastas (%s) – atkuriamos tik paskutinės kainos", exc)
        return latest, None
    _check_schema(history, "history.json")
    if not isinstance(history.get("stations"), dict):
        raise SeedError("history.json: nėra stations objekto")
    return latest, history


_DEFER = object()


def _restore_station(conn: sqlite3.Connection, s: Any, now_iso: str,
                     defer_taken: bool) -> Any:
    """(seed_id, local_id) | None (netinkama stotis) | _DEFER (id užimtas, defer_taken).

    Užimto id stotys atidedamos į antrą praėjimą: naujas id (max+1) suteikiamas tik
    po to, kai visos laisvų id stotys jau įrašytos – kitaip naujas id galėtų
    „pavogti“ kitos seed stoties id ir sukelti grandininį perrašymą.
    """
    if not isinstance(s, dict):
        return None
    sid, key = s.get("id"), _str(s.get("key"))
    lat, lon = _valid_coord(s.get("lat"), 90), _valid_coord(s.get("lon"), 180)
    if (isinstance(sid, bool) or not isinstance(sid, int) or not 0 < sid < 2 ** 53
            or not key or lat is None or lon is None):
        return None
    waze_id = key[5:] if key.startswith("waze:") else None
    osm_id = None if waze_id else key
    col, val = ("waze_id", waze_id) if waze_id else ("osm_id", osm_id)
    row = conn.execute(f"SELECT id FROM stations WHERE {col} = ?", (val,)).fetchone()
    if row is not None:  # jau yra (ne tuščia DB) – paliekam vietinį įrašą
        return sid, row["id"]
    taken = conn.execute("SELECT 1 FROM stations WHERE id = ?", (sid,)).fetchone()
    vals = (osm_id, waze_id, _str(s.get("name")), _str(s.get("brand")),
            _str(s.get("address")), _str(s.get("city"), 80), lat, lon,
            _source_for_key(key), now_iso, now_iso)
    cols = ("osm_id, waze_id, name, brand, address, city, lat, lon, source, "
            "created_at, updated_at")
    if taken and defer_taken:
        return _DEFER
    if taken:
        log.warning("Seed: id %s užimtas – stotis %s gauna naują id", sid, key)
        cur = conn.execute(f"INSERT INTO stations ({cols}) VALUES (?,?,?,?,?,?,?,?,?,?,?)", vals)
    else:
        cur = conn.execute(f"INSERT INTO stations (id, {cols}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (sid,) + vals)
    return sid, int(cur.lastrowid)


def apply_seed(conn: sqlite3.Connection, latest: dict, history: Optional[dict],
               now: Optional[datetime] = None) -> dict:
    """Atkuria seed'ą vienoje transakcijoje (klaidos atveju – rollback).

    Laikai iš ateities (> now + 1 val.) ignoruojami; pasikartojantys `id` – praleidžiami.
    """
    now = now or freshness.utcnow()
    now_iso = db.utcnow_iso()
    checked = _seed_time(latest.get("generated_at"), now) or now_iso
    st = {"stations": 0, "skipped": 0, "duplicates": 0, "prices": 0, "history": 0,
          "remapped": 0}
    id_map: dict[int, int] = {}
    seen_ids: set = set()
    try:
        restored: list[tuple[dict, int]] = []
        deferred = []
        for s in latest["stations"]:  # 1 praėjimas: laisvi id išsaugomi tokie patys
            sid = s.get("id") if isinstance(s, dict) else None
            if isinstance(sid, int) and not isinstance(sid, bool):
                if sid in seen_ids:
                    log.warning("Seed: pasikartojantis id %s praleistas", sid)
                    st["duplicates"] += 1
                    continue
                seen_ids.add(sid)
            res = _restore_station(conn, s, now_iso, defer_taken=True)
            if res is _DEFER:
                deferred.append(s)
            elif res is None:
                st["skipped"] += 1
            else:
                restored.append((s, res))
        for s in deferred:            # 2 praėjimas: užimti id -> nauji (max+1)
            restored.append((s, _restore_station(conn, s, now_iso, defer_taken=False)))
        for s, (seed_id, local_id) in restored:
            id_map[seed_id] = local_id
            st["stations"] += 1
            st["remapped"] += seed_id != local_id
            prices = s.get("prices") if isinstance(s.get("prices"), dict) else {}
            for fuel in db.FUELS:
                p = prices.get(fuel)
                price = _valid_price(p.get("price")) if isinstance(p, dict) else None
                if price is None:
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO current_prices (station_id, fuel, price, prev_price, "
                    "updated_at_source, checked_at, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (local_id, fuel, price, _valid_price(p.get("prev_price")),
                     _seed_time(p.get("updated_at"), now), checked, SEED_SOURCE))
                st["prices"] += cur.rowcount
        if history is not None:
            st["history"] = _restore_history(conn, history["stations"], id_map, now)
        for job, t in (("osm", latest.get("last_osm_sync")),
                       (SEED_SOURCE, latest.get("last_successful_sync"))):
            t = _seed_time(t, now)
            if t:
                conn.execute(
                    "INSERT INTO sync_log (job, region, started_at, finished_at, status, "
                    "message) VALUES (?, 'LT', ?, ?, 'ok', 'atkurta iš ankstesnio eksporto')",
                    (job, t, t))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return st


def _restore_history(conn: sqlite3.Connection, stations: dict, id_map: dict[int, int],
                     now: datetime) -> int:
    added = 0
    for sid_s, fuels in stations.items():
        if not (isinstance(sid_s, str) and sid_s.isascii() and sid_s.isdigit()):
            continue
        local = id_map.get(int(sid_s))
        if local is None or not isinstance(fuels, dict):
            continue
        for fuel, series in fuels.items():
            if fuel not in db.FUELS or not isinstance(series, list):
                continue
            for point in series:
                if not (isinstance(point, list) and len(point) == 2):
                    continue
                t, price = _seed_time(point[0], now), _valid_price(point[1])
                if t is None or price is None:
                    continue
                exists = conn.execute(
                    "SELECT 1 FROM price_history WHERE station_id = ? AND fuel = ? "
                    "AND recorded_at = ? AND abs(price - ?) < ?",
                    (local, fuel, t, price, db.PRICE_EPSILON)).fetchone()
                if exists:
                    continue
                conn.execute("INSERT INTO price_history (station_id, fuel, price, recorded_at, "
                             "source) VALUES (?, ?, ?, ?, ?)", (local, fuel, price, t, SEED_SOURCE))
                added += 1
    return added


# --------------------------------------------------------------------------
# EV (7 etapas): ev.json, ev_stats.json, seed atkūrimas
# --------------------------------------------------------------------------
EV_SOURCE = "AB „Via Lietuva“ (OCPI 2.3.0)"
EV_LICENSE = "CC BY 4.0"
EV_STATS_DAYS = 400
MAX_EV_SEED_STATIONS = 8000
_EV_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,8}:[0-9]{1,9}$")
_EV_STD = {"CCS2", "TYPE2", "CHADEMO", "OTHER"}
_EV_PCS = {"AC", "DC", "HPC"}


def _ev_int(v: Any, lo: int, hi: int) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _ev_price(v: Any) -> Optional[float]:
    """Kaina: None arba 0..2.5 (nemokama = 0). Kita -> ValueError."""
    if v is None:
        return None
    f = _safe_float(v)
    if f is None or not 0 <= f <= ev_vialietuva.P_MAX:
        raise ValueError("kaina")
    return round(f, 3)


def _clean_cn(cn: Any) -> list[dict]:
    """Seed `cn` -> kanoninis sąrašas; netinkamas -> ValueError."""
    if not isinstance(cn, list) or not 1 <= len(cn) <= 8:
        raise ValueError("cn")
    out = []
    for c in cn:
        if not isinstance(c, dict) or c.get("t") not in _EV_STD or c.get("pc") not in _EV_PCS:
            raise ValueError("cn[]")
        kw = c.get("kw")
        if kw is not None and _ev_int(kw, 0, 1000) is None:
            raise ValueError("kw")
        a, n = _ev_int(c.get("a"), 0, 200), _ev_int(c.get("n"), 0, 200)
        if a is None or n is None or a > n:
            raise ValueError("a/n")
        d: dict[str, Any] = {"t": c["t"], "pc": c["pc"], "kw": kw or None, "p": _ev_price(c.get("p"))}
        fn = c.get("fn")
        if c.get("fee") == 1 and isinstance(fn, str) and fn.strip():
            d["fee"] = 1
            d["fn"] = ev_vialietuva.clean_text(fn, 120)
        if c.get("tod") == 1:
            d["tod"] = 1
        d["a"], d["n"] = a, n
        out.append(d)
    return out


def _ev_seed_station(s: Any) -> Optional[dict]:
    """ev.json stotelė (T) -> dict, tinkantis ev_vialietuva.station_params; netinkama -> None."""
    try:
        if not isinstance(s, dict):
            return None
        key = s.get("k")
        if not isinstance(key, str) or not _EV_KEY_RE.match(key):
            return None
        lat, lon = _safe_float(s.get("la")), _safe_float(s.get("lo"))
        if lat is None or lon is None or not (53.8 <= lat <= 56.5 and 20.9 <= lon <= 26.9):
            return None
        a, t = _ev_int(s.get("a"), 0, 200), _ev_int(s.get("t"), 0, 200)
        d, u = _ev_int(s.get("d"), 0, 200), _ev_int(s.get("u"), 0, 200)
        if None in (a, t, d, u) or a + d + u > t:
            return None
        if s.get("pc") not in _EV_PCS:
            return None
        kw = s.get("kw")
        if kw is not None and _ev_int(kw, 0, 1000) is None:
            return None
        _ev_price(s.get("p"))   # None arba 0..2.5, kitaip ValueError -> atmetama
        cn = _clean_cn(s.get("cn"))
        st = {
            "key": key,
            "name": ev_vialietuva.clean_text(s.get("n"), 80) or key,
            "operator": ev_vialietuva.clean_text(s.get("o"), 40) or "Kita",
            "address": ev_vialietuva.clean_text(s.get("ad"), 80),
            "city": ev_vialietuva.clean_text(s.get("c"), 40),
            "lat": round(lat, 5), "lon": round(lon, 5), "cn": cn,
            "a": a, "t": t, "d": d, "u": u,
        }
        st.update(ev_vialietuva.summarize_cn(cn))
        return st
    except (ValueError, TypeError, KeyError):
        return None


def load_ev_seed(src: str) -> tuple[Optional[dict], Optional[dict]]:
    """(ev.json, ev_stats.json) – kiekvienas None, jei 404 / failo nėra. Kita klaida -> SeedError."""
    docs = []
    for name in ("ev.json", "ev_stats.json"):
        try:
            doc = _load_one(src, name)
        except SeedError as exc:
            if exc.not_found:
                log.warning("EV seed %s nerastas (%s) – pirmas startas", name, exc)
                docs.append(None)
                continue
            raise
        _check_schema(doc, name)
        docs.append(doc)
    ev, stats = docs
    if ev is not None:
        if not isinstance(ev.get("stations"), list):
            raise SeedError("ev.json: nėra stations sąrašo")
        if len(ev["stations"]) > MAX_EV_SEED_STATIONS:
            raise SeedError("ev.json: per daug stotelių")
    if stats is not None and not isinstance(stats.get("classes"), dict):
        raise SeedError("ev_stats.json: nėra classes objekto")
    return ev, stats


def _ev_seed_backoff() -> list[float]:
    """Pauzės tarp EV seed bandymų (s). Env `KURO_EV_SEED_BACKOFF`, pvz. "2,5" arba "0,0"."""
    raw = os.environ.get("KURO_EV_SEED_BACKOFF", "2,5")
    try:
        out = [max(0.0, min(60.0, float(x))) for x in raw.split(",") if x.strip()]
    except ValueError:
        out = [2.0, 5.0]
    return out or [2.0, 5.0]


def load_ev_seed_retry(src: str) -> tuple[Optional[dict], Optional[dict]]:
    """`load_ev_seed` iki 3 bandymų su backoff (404 = ne klaida, kartojimo nėra)."""
    delays = _ev_seed_backoff()
    for attempt in range(3):
        try:
            return load_ev_seed(src)
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                raise
            d = delays[min(attempt, len(delays) - 1)]
            log.warning("EV seed bandymas %d/3 nepavyko (%s) – kartojama po %.1f s",
                        attempt + 1, exc, d)
            http_util._sleep(d)
    raise AssertionError("nepasiekiama")


def apply_ev_seed(conn: sqlite3.Connection, ev: Optional[dict], stats: Optional[dict],
                  now: Optional[datetime] = None) -> dict[str, int]:
    """Atkuria ev_stations (upsert pagal k, checked_at = seed generated_at) ir ev_daily_stats."""
    now = now or freshness.utcnow()
    res = {"stations": 0, "skipped": 0, "stats": 0}
    try:
        if ev is not None:
            seed_time = _seed_time(ev.get("generated_at"), now) or db.utcnow_iso()
            for s in ev["stations"]:
                st = _ev_seed_station(s)
                if st is None:
                    res["skipped"] += 1
                    continue
                ts = _seed_time(s.get("ts"), now) if isinstance(s, dict) else None
                st["ts"] = ts
                conn.execute(ev_vialietuva._UPSERT_SQL, ev_vialietuva.station_params(st, seed_time))
                res["stations"] += 1
            if res["skipped"] > 0.2 * max(1, len(ev["stations"])):
                raise SeedError(f"ev.json: per daug netinkamų stotelių ({res['skipped']})")
        if stats is not None:
            today = db.local_date_str(now)
            for cls in db.EV_CLASSES:
                items = stats["classes"].get(cls)
                if not isinstance(items, list):
                    continue
                for it in items[:EV_STATS_DAYS + 50]:
                    if not isinstance(it, dict):
                        continue
                    day = _valid_date(it.get("d"))
                    if day is None or day > today:
                        continue
                    mn, mx, av = (_ev_stat_price(it.get(k)) for k in ("min", "max", "avg"))
                    if None in (mn, mx, av) or not (mn <= av <= mx):
                        continue
                    med = _ev_stat_price(it.get("med"))
                    if med is not None and not (mn <= med <= mx):
                        continue
                    n = _ev_int(it.get("n"), 0, MAX_SEED_STATIONS) or 0
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO ev_daily_stats (date, power_class, min_price, "
                        "max_price, avg_price, median_price, min_operator, min_city, "
                        "max_operator, max_city, station_count, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (day, cls, mn, mx, av, med, _str(it.get("min_o"), 40),
                         _str(it.get("min_c"), 40), _str(it.get("max_o"), 40),
                         _str(it.get("max_c"), 40), n,
                         _seed_time(it.get("u"), now) or db.utcnow_iso()))
                    res["stats"] += cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return res


def _ev_stat_price(v: Any) -> Optional[float]:
    p = _safe_float(v)
    return round(p, 3) if p is not None and db.EV_PRICE_MIN <= p <= db.EV_PRICE_MAX else None


def ev_sync_ok_since(conn: sqlite3.Connection, since_iso: str) -> bool:
    """Ar šio paleidimo metu EV sync pavyko (sync_log job='ev', ok/partial)."""
    return conn.execute(
        "SELECT 1 FROM sync_log WHERE job = 'ev' AND status IN ('ok', 'partial') "
        "AND started_at >= ? LIMIT 1", (since_iso,)).fetchone() is not None


def build_ev(conn: sqlite3.Connection, now: datetime, sync_ok: bool,
             history_restored: bool = False) -> Optional[dict]:
    """ev.json turinys arba None (DB neturi EV stotelių)."""
    stations = []
    for r in conn.execute("SELECT * FROM ev_stations ORDER BY ev_key LIMIT ?",
                          (MAX_EV_SEED_STATIONS,)):
        try:
            cn = json.loads(r["connectors_json"])
        except ValueError:
            continue
        t = {"k": r["ev_key"], "n": r["name"], "o": r["operator"], "ad": r["address"] or "",
             "c": r["city"] or "", "la": round(r["lat"], 5), "lo": round(r["lon"], 5),
             "kw": int(round(r["max_kw"])) if r["max_kw"] else None, "pc": r["power_class"],
             "p": r["min_price_kwh"], "a": r["available_count"], "t": r["total_count"],
             "d": r["down_count"], "u": r["unknown_count"]}
        if r["updated_at_source"]:
            t["ts"] = r["updated_at_source"]
        t["cn"] = cn
        stations.append(t)
    if not stations:
        return None
    synced = None
    if sync_ok:
        synced = conn.execute("SELECT MAX(finished_at) FROM sync_log WHERE job = 'ev' "
                              "AND status IN ('ok', 'partial')").fetchone()[0]
    if synced is None:
        synced = conn.execute("SELECT MAX(checked_at) FROM ev_stations").fetchone()[0]
    return {"schema_version": SCHEMA_VERSION, "generated_at": freshness.to_iso(now),
            "ev_sync_ok": bool(sync_ok), "ev_synced_at": synced,
            "ev_history_restored": bool(history_restored),
            "source": EV_SOURCE, "license": EV_LICENSE,
            "count": len(stations), "stations": stations}


def build_ev_stats(conn: sqlite3.Connection, now: datetime,
                   history_restored: bool = False) -> dict:
    since = db.local_date_str(now - timedelta(days=EV_STATS_DAYS - 1))
    classes: dict[str, list] = {}
    for cls in db.EV_CLASSES:
        classes[cls] = [
            {"d": r["date"], "min": round(r["min_price"], 3), "max": round(r["max_price"], 3),
             "avg": round(r["avg_price"], 3),
             "med": round(r["median_price"], 3) if r["median_price"] is not None else None,
             "n": r["station_count"], "min_o": r["min_operator"], "min_c": r["min_city"],
             "max_o": r["max_operator"], "max_c": r["max_city"], "u": r["updated_at"]}
            for r in conn.execute(
                "SELECT * FROM ev_daily_stats WHERE power_class = ? AND date >= ? "
                "ORDER BY date ASC", (cls, since))]
    return {"schema_version": SCHEMA_VERSION, "generated_at": freshness.to_iso(now),
            "ev_history_restored": bool(history_restored), "classes": classes}


def export_ev(conn: sqlite3.Connection, out_dir: str, now: datetime, sync_ok: bool,
              history_restored: bool = False) -> dict:
    """Įrašo ev.json + ev_stats.json. Be EV duomenų (nei sync, nei seed) – nerašo."""
    ev = build_ev(conn, now, sync_ok, history_restored)
    if ev is None:
        log.warning("EV duomenų nėra (nei sync, nei seed) – ev.json NErašomas")
        return {}
    sizes = write_files_atomic(out_dir, {"ev_stats.json": dumps(build_ev_stats(conn, now, history_restored)),
                                         "ev.json": dumps(ev)})
    for name, sz in sizes.items():
        log.info("Įrašyta %s: %.1f KB (gzip %.1f KB)", os.path.join(out_dir, name),
                 sz["bytes"] / 1024, sz["gzip_bytes"] / 1024)
    return sizes


# --------------------------------------------------------------------------
# Paleidimas
# --------------------------------------------------------------------------
def _sync(conn: sqlite3.Connection) -> bool:
    """run_all.sync_all(); True, jei bent vienas kainų šaltinis ok/partial."""
    try:
        res = run_all.sync_all(conn)
    except Exception as exc:  # noqa: BLE001
        log.error("Sinchronizacija nepavyko: %s", exc)
        return False
    statuses = [r.get("status") for r in (res.get("prices") or {}).values()
                if isinstance(r, dict)]
    log.info("Sinchronizacija baigta: osm=%s, kainų šaltiniai=%s",
             res.get("osm") if isinstance(res.get("osm"), str) else "atnaujinta", statuses)
    return any(s in ("ok", "partial") for s in statuses)


def load_seed_stats(src: str) -> Optional[dict]:
    """Optional `stats.json` iš seed šaltinio (404 -> None, kita klaida -> SeedError)."""
    try:
        doc = _load_one(src, "stats.json")
    except SeedError as exc:
        if exc.not_found:
            log.warning("Seed stats.json nerastas (%s) – kasdienė statistika pradedama kaupti", exc)
            return None
        raise
    _check_schema(doc, "stats.json")
    if not isinstance(doc.get("fuels"), dict):
        raise SeedError("stats.json: nėra fuels objekto")
    return doc


def _valid_date(v: Any) -> Optional[str]:
    if not isinstance(v, str) or len(v) != 10:
        return None
    try:
        dt = datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        return None
    return v if dt.year >= 2020 else None


def _stats_price(v) -> Optional[float]:
    p = _valid_price(v)
    return p if p is not None and STATS_MIN_PRICE <= p <= STATS_MAX_PRICE else None


def restore_stats(conn: sqlite3.Connection, stats_doc: Optional[dict],
                  now: Optional[datetime] = None) -> int:
    """Atkuria `daily_stats` eilutes iš ankstesnio `stats.json` (idempotentiška)."""
    if not stats_doc or not isinstance(stats_doc.get("fuels"), dict):
        return 0
    now = now or freshness.utcnow()
    today = db.local_date_str(now)
    now_iso = db.utcnow_iso()
    added = 0
    try:
        for fuel, items in stats_doc["fuels"].items():
            if fuel not in db.FUELS or not isinstance(items, list):
                continue
            for it in items[:4000]:
                if not isinstance(it, dict):
                    continue
                day = _valid_date(it.get("d"))
                if day is None or day > today:
                    continue
                min_p = _stats_price(it.get("min"))
                max_p = _stats_price(it.get("max"))
                avg_p = _stats_price(it.get("avg"))
                if min_p is None or max_p is None or avg_p is None or not (min_p <= avg_p <= max_p):
                    continue
                med_p = _stats_price(it.get("med"))
                if med_p is not None and not (min_p <= med_p <= max_p):
                    continue
                n = it.get("n")
                n = int(n) if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= MAX_SEED_STATIONS else 0
                upd = _seed_time(it.get("u"), now) or now_iso
                cur = conn.execute(
                    """INSERT OR IGNORE INTO daily_stats (
                           date, fuel, min_price, max_price, avg_price, median_price,
                           min_station_id, min_station_name, min_city,
                           max_station_id, max_station_name, max_city,
                           station_count, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, NULL, ?, ?, ?, ?)""",
                    (
                        day, fuel, round(min_p, 3), round(max_p, 3), round(avg_p, 3),
                        round(med_p, 3) if med_p is not None else None,
                        _str(it.get("min_s"), 120), _str(it.get("min_c"), 80),
                        _str(it.get("max_s"), 120), _str(it.get("max_c"), 80),
                        n, upd,
                    ),
                )
                added += cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return added


def export(conn: sqlite3.Connection, out_dir: str, history_days: int = DEFAULT_HISTORY_DAYS,
           sync_ok: Optional[bool] = None, now: Optional[datetime] = None,
           seed_ok: Optional[bool] = None, history_restored: bool = False) -> dict[str, dict]:
    now = now or freshness.utcnow()
    fresh_sync = sync_ok is True   # šio paleidimo ENA sinchronizavimas pavyko
    if sync_ok is None:
        sync_ok = last_price_attempt_ok(conn)
    # Naują dienos eilutę rašome TIK po sėkmingo šio paleidimo sinchronizavimo (ne iš senų kainų).
    if fresh_sync:
        try:
            db.record_daily_stats(conn, now=now)
        except Exception as exc:  # noqa: BLE001
            log.warning("Nepavyko atnaujinti daily_stats eksporto metu: %s", exc)
    latest = build_latest(conn, now, sync_ok)
    latest["seed_ok"] = seed_ok
    latest["history_restored"] = bool(history_restored)
    history = build_history(conn, now, history_days)
    stats = build_stats(conn, now)
    files = {
        "history.json": dumps(history),
        "stats.json": dumps(stats),
        "latest.json": dumps(latest),
    }
    sizes = write_files_atomic(out_dir, files)
    for name, sz in sizes.items():
        log.info("Įrašyta %s: %.1f KB (gzip %.1f KB)", os.path.join(out_dir, name),
                 sz["bytes"] / 1024, sz["gzip_bytes"] / 1024)
    return sizes


def run(out_dir: str, db_path: Optional[str] = None, sync: bool = False,
        seed_from: Optional[str] = None, history_days: int = DEFAULT_HISTORY_DAYS,
        min_priced: int = DEFAULT_MIN_PRICED, allow_clean_start: bool = False) -> int:
    conn = db.get_connection(db_path or db.get_db_path())
    try:
        db.init_db(conn)
        prices_q.register_sql_functions(conn)
        run_start = db.utcnow_iso()
        seeded = False
        seed_ok: Optional[bool] = None       # None – seed neprašytas
        history_restored = False
        if seed_from:
            seed_ok = False
            try:
                latest, history = load_seed(seed_from)
                stats_seed = load_seed_stats(seed_from)
                st = apply_seed(conn, latest, history)  # klaidos atveju – rollback
                st["daily_stats"] = restore_stats(conn, stats_seed)
                seeded = st["stations"] > 0
                seed_ok = True
                history_restored = history is not None
                log.info("Seed atkurtas: %s", st)
            except Exception as exc:  # noqa: BLE001 – įsk. RecursionError, OverflowError
                not_found = isinstance(exc, SeedError) and exc.not_found
                if not_found:
                    log.warning("Seed nerastas (%s) – pirmas paleidimas, švarus startas", exc)
                elif allow_clean_start:
                    log.warning("Seed nepavyko (%s: %s) – --allow-clean-start: švarus startas, "
                                "ankstesnė istorija bus prarasta", type(exc).__name__, exc)
                else:
                    log.error("Seed nepavyko (%s: %s) – failai NErašomi, kad nebūtų prarasta "
                              "istorija (exit %d; jėgos startui --allow-clean-start)",
                              type(exc).__name__, exc, EXIT_SEED_FAILED)
                    return EXIT_SEED_FAILED
        ev_seed_failed = False
        ev_history_restored = False
        if seed_from:
            try:
                ev_doc, ev_stats_doc = load_ev_seed_retry(seed_from)
                log.info("EV seed atkurtas: %s", apply_ev_seed(conn, ev_doc, ev_stats_doc))
                ev_history_restored = ev_stats_doc is not None
            except Exception as exc:  # noqa: BLE001 – EV klaida degalų neblokuoja
                if allow_clean_start:
                    log.warning("EV seed nepavyko (%s: %s) – --allow-clean-start: švarus EV startas",
                                type(exc).__name__, exc)
                else:
                    ev_seed_failed = True
                    log.error("EV seed nepavyko (%s: %s) – ev.json publikuojamas tik jei EV "
                              "sync pavyks (ev_history_restored=false); degalai publikuojami "
                              "toliau", type(exc).__name__, exc)
        sync_ok = None
        if sync:
            sync_ok = _sync(conn)
        priced = count_priced(conn)
        if priced < min_priced:
            log.error("Per mažai degalinių su kainomis: %d < %d – failai NErašomi "
                      "(ankstesnis eksportas paliekamas nepakeistas)", priced, min_priced)
            return EXIT_TOO_LITTLE
        if sync and not sync_ok:
            log.warning("Sinchronizacija nepavyko – eksportuojami %s duomenys "
                        "(sync_ok=false, last_successful_sync=%s)",
                        "seed'o" if seeded else "esami DB", last_successful_sync(conn))
        export(conn, out_dir, history_days, bool(sync_ok) if sync_ok is not None else None, seed_ok=seed_ok,
               history_restored=history_restored)
        log.info("Eksportuota: %d degalinių su kainomis", priced)
        try:   # EV niekada neblokuoja degalų publikavimo
            ev_live = bool(sync) and ev_sync_ok_since(conn, run_start)
            if ev_seed_failed and not ev_live:
                log.warning("EV failai praleisti (seed klaida ir EV sync nepavyko) – "
                            "gyvas EV neperrašomas")
            else:
                export_ev(conn, out_dir, freshness.utcnow(), ev_live,
                          ev_history_restored and not ev_seed_failed)
        except Exception as exc:  # noqa: BLE001
            log.error("EV eksportas nepavyko (degalai įrašyti): %s: %s", type(exc).__name__, exc)
        return EXIT_OK
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Kuro Sargas statinių JSON eksportas")
    ap.add_argument("--out", default=DEFAULT_OUT, help="išvesties katalogas")
    ap.add_argument("--db", help="SQLite failas (numatyta KURO_DB_PATH arba backend/data)")
    ap.add_argument("--sync", action="store_true", help="prieš eksportą paleisti sync_all()")
    ap.add_argument("--seed-from", help="ankstesnio eksporto URL arba katalogas")
    ap.add_argument("--history-days", type=int, default=DEFAULT_HISTORY_DAYS)
    ap.add_argument("--min-priced", type=int, default=DEFAULT_MIN_PRICED)
    ap.add_argument("--allow-clean-start", action="store_true",
                    help="seed klaida (ne 404) neblokuoja eksporto – istorija prarandama")
    args = ap.parse_args(argv)
    if not 1 <= args.history_days <= 365:
        ap.error("--history-days turi būti 1–365")
    if args.min_priced < 0:
        ap.error("--min-priced turi būti >= 0")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        return run(args.out, args.db, args.sync, args.seed_from, args.history_days,
                   args.min_priced, args.allow_clean_start)
    except Exception as exc:  # noqa: BLE001
        log.exception("Eksportas nepavyko: %s", exc)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
