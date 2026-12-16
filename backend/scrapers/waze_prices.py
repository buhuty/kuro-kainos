"""Waze degalinių kainų adapteris (Lietuvos miestai + magistralės).

BŪSENA (2026-12-16 tyrimas): viešieji Waze Live Map API endpoint'ai
(`/live-map/api/georss`, `/live-map/api/autocomplete/`, `/live-map/api/venues/…`,
`/row-SearchServer/mozi`) be naršyklės anti-bot slapukų grąžina HTTP 403,
`/row-rtserver/web/TGeoRSS` – 404. Apsaugos NEapeinamos. Todėl adapteris
pagal nutylėjimą run_all.py neįjungtas (žr. KURO_PRICE_SOURCES), o pirmi du
403 (arba 5 bet kokios klaidos) iš eilės nutraukia likusius regionus.

Parseris `parse_waze_venues()` nepriklauso nuo tinklo ir priima kelias
Waze venue JSON formas (žr. tests/fixtures/waze_sample.json).

CLI:
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.waze_prices --region vilnius
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from backend import database as db
from backend.scrapers import http_util
from backend.scrapers.geo import (in_bbox, match_station, nearest_city, normalize_brand,
                                  resolve_regions, split_bbox, strip_diacritics)

log = logging.getLogger(__name__)

JOB = "waze"
SOURCE = "waze"
WAZE_GEORSS_URL = os.environ.get("WAZE_GEORSS_URL",
                                 "https://www.waze.com/live-map/api/georss")
WAZE_HEADERS = {"Referer": "https://www.waze.com/live-map/"}
TILE_MAX_DEG = 0.25
MAX_CONSECUTIVE_BLOCKS = 2  # tiek 403 iš eilės -> likusieji regionai praleidžiami
MAX_CONSECUTIVE_ERRORS = 5  # tiek bet kokių klaidų iš eilės -> sustojama
PRICE_MIN, PRICE_MAX = 0.30, 5.00  # €/l sanity ribos


# --------------------------------------------------------------------------
# Parseris (be tinklo)
# --------------------------------------------------------------------------
def map_fuel_type(raw: Any) -> Optional[str]:
    """Waze kuro tipo pavadinimas -> '95' | '98' | 'D' | 'LPG' | None."""
    if raw is None:
        return None
    k = strip_diacritics(str(raw)).lower().strip()
    k = re.sub(r"[\s\-]+", "_", k)
    if re.search(r"lpg|autogas|auto_gas|snd|propan|\bgpl\b|^gpl$", k):
        return "LPG"
    if re.search(r"cng|lng|metan|electric|adblue|hvo|e85", k):
        return None
    if re.search(r"diesel|dyzel|^d$|^dt$|gasoil|gas_oil|^dk$", k):
        return "D"
    if re.search(r"98|100", k):
        return "98"
    if "95" in k:
        return "95"
    if re.search(r"premium|super_plus|v_power", k):
        return "98"
    if re.search(r"regular|unleaded|benzin|petrol|gasoline|^gas$|super|e10|e5", k):
        return "95"
    return None


def epoch_to_iso(value: Any) -> Optional[str]:
    """ms/s epoch arba ISO eilutė -> 'YYYY-MM-DDTHH:MM:SSZ' (UTC)."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str) and not re.fullmatch(r"\d+(\.\d+)?", value.strip()):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts) or ts <= 0:
        return None
    if ts > 1e11:  # milisekundės
        ts /= 1000.0
    try:
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _coords(v: dict) -> tuple[Optional[float], Optional[float]]:
    cands = [
        (v.get("lat"), v.get("lon")), (v.get("lat"), v.get("lng")),
        (v.get("latitude"), v.get("longitude")),
    ]
    for key in ("location", "latLng", "latlng", "position", "geometry"):
        loc = v.get(key)
        if isinstance(loc, dict):
            cands += [(loc.get("y"), loc.get("x")), (loc.get("lat"), loc.get("lon")),
                      (loc.get("lat"), loc.get("lng"))]
            if isinstance(loc.get("coordinates"), list) and len(loc["coordinates"]) >= 2:
                cands.append((loc["coordinates"][1], loc["coordinates"][0]))
    for lat, lon in cands:
        if isinstance(lat, bool) or isinstance(lon, bool):
            continue
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            return lat, lon
    return None, None


def _iter_price_entries(v: dict) -> Iterable[tuple[Any, Any, Any]]:
    """(fuel_raw, price_raw, updated_raw) iš įvairių Waze formų."""
    venue_updated = v.get("lastUpdated") or v.get("updateTime")
    for key in ("prices", "gasPrices", "fuelPrices"):
        block = v.get(key)
        if isinstance(block, list):
            for p in block:
                if not isinstance(p, dict):
                    continue
                fuel = (p.get("fuelType") or p.get("gasType") or p.get("product")
                        or p.get("type") or p.get("name") or p.get("id"))
                upd = (p.get("lastUpdated") or p.get("updateTime") or p.get("updated")
                       or p.get("lastUpdate") or venue_updated)
                yield fuel, p.get("price"), upd
        elif isinstance(block, dict):
            for fuel, p in block.items():
                if isinstance(p, dict):
                    upd = (p.get("lastUpdated") or p.get("updateTime")
                           or p.get("updated") or venue_updated)
                    yield fuel, p.get("price"), upd
                else:
                    yield fuel, p, venue_updated


def _is_gas_station(v: dict) -> bool:
    cats = v.get("categories") or v.get("category") or []
    if not isinstance(cats, (list, tuple)):
        cats = [cats]
    cats = [str(c).upper() for c in cats]
    if any("GAS_STATION" in c or "FUEL" in c for c in cats):
        return True
    return bool(v.get("prices") or v.get("gasPrices") or v.get("fuelPrices"))


def _venue_list(data: Any) -> list:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("venues", "results", "data", "items"):
        val = data.get(key)
        if isinstance(val, list):
            return val
        if isinstance(val, dict):
            nested = _venue_list(val)
            if nested:
                return nested
    return []


def parse_waze_venues(data: Any) -> list[dict]:
    """Waze JSON -> [{venue_id, name, brand, lat, lon, address, city, prices:[...]}].

    prices: [{"fuel": '95'|'98'|'D'|'LPG', "price": float, "updated_at_source": ISO|None}]
    Praleidžiamos ne degalinės, venue be koordinačių, nesuprantami kuro tipai ir
    nerealios kainos. Tam pačiam kuro tipui paliekama naujausia kaina.
    """
    out = []
    for v in _venue_list(data):
        if not isinstance(v, dict) or not _is_gas_station(v):
            continue
        vid = v.get("id") or v.get("venueId") or v.get("venue_id")
        if vid is None or isinstance(vid, bool) or not isinstance(vid, (str, int)):
            continue
        lat, lon = _coords(v)
        if lat is None:
            continue
        best: dict[str, dict] = {}
        for fuel_raw, price_raw, upd_raw in _iter_price_entries(v):
            fuel = map_fuel_type(fuel_raw)
            if isinstance(price_raw, bool) or not isinstance(price_raw, (int, float, str)):
                continue
            try:
                price = float(price_raw)
            except (TypeError, ValueError):
                continue
            if fuel is None or not math.isfinite(price) or not (PRICE_MIN <= price <= PRICE_MAX):
                continue
            upd = epoch_to_iso(upd_raw)
            prev = best.get(fuel)
            if prev is None or (upd or "") > (prev["updated_at_source"] or ""):
                best[fuel] = {"fuel": fuel, "price": round(price, 3), "updated_at_source": upd}
        addr = v.get("address")
        if isinstance(addr, dict):
            street = " ".join(str(x) for x in (addr.get("street"), addr.get("houseNumber")) if x)
            city = addr.get("city")
        else:
            street = " ".join(str(x) for x in (v.get("street"), v.get("houseNumber")) if x)
            city = v.get("city")
        name = str(v.get("name") or v.get("brand") or "").strip()
        out.append({
            "venue_id": str(vid),
            "name": name or None,
            "brand": normalize_brand({"brand": v.get("brand"), "name": name}),
            "lat": lat, "lon": lon,
            "address": street.strip() or None,
            "city": (str(city).strip() if city else None) or nearest_city(lat, lon),
            "prices": sorted(best.values(), key=lambda p: p["fuel"]),
        })
    return out


# --------------------------------------------------------------------------
# DB įrašymas
# --------------------------------------------------------------------------
def _resolve_venue_station(conn: sqlite3.Connection, v: dict, st: dict, source: str) -> int:
    row = conn.execute("SELECT id FROM stations WHERE waze_id = ?", (v["venue_id"],)).fetchone()
    if row is not None:
        st["matched"] += 1
        return row["id"]
    near = match_station(conn, v["lat"], v["lon"], v["brand"], max_m=150)
    if near is not None:
        db.set_station_waze_id(conn, near["id"], v["venue_id"])
        st["matched"] += 1
        return near["id"]
    station_id = db.upsert_station(
        conn, f"waze/{v['venue_id']}", v["name"], v["brand"], v["address"],
        v["city"], v["lat"], v["lon"], source=source, waze_id=v["venue_id"])
    st["created"] += 1
    return station_id


def store_venues(conn: sqlite3.Connection, venues: list[dict], source: str = SOURCE) -> dict:
    """Susieja venue su degalinėmis (<150 m) arba sukuria naujas; įrašo kainas.

    Vienos degalinės ar kainos klaida (sqlite3.Error, ValueError) tik praleidžiama.
    """
    st = {"venues": 0, "matched": 0, "created": 0, "prices": 0, "changed": 0,
          "stale": 0, "skipped": 0}
    for v in venues:
        st["venues"] += 1
        try:
            station_id = _resolve_venue_station(conn, v, st, source)
        except (sqlite3.Error, ValueError) as exc:
            log.warning("Waze venue %s praleista: %s", v.get("venue_id"), exc)
            st["skipped"] += 1
            continue
        for p in v["prices"]:
            try:
                res = db.upsert_price(conn, station_id, p["fuel"], p["price"],
                                      p["updated_at_source"], source)
            except (sqlite3.Error, ValueError) as exc:
                log.warning("Waze kaina %s/%s praleista: %s", v.get("venue_id"), p.get("fuel"), exc)
                st["skipped"] += 1
                continue
            st["prices"] += 1
            if res in ("new", "changed"):
                st["changed"] += 1
            elif res == "stale":
                st["stale"] += 1
    return st


def fetch_tile(bbox) -> Any:
    s, w, n, e = bbox
    params = {"top": n, "bottom": s, "left": w, "right": e,
              "env": "row", "types": "venues"}
    return http_util.fetch_json(WAZE_GEORSS_URL, params=params, headers=WAZE_HEADERS,
                                timeout=20, retries=2)


def _bbox_contains(outer, inner) -> bool:
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and outer[2] >= inner[2] and outer[3] >= inner[3])


def _abort_reason(blocked_streak: int, error_streak: int) -> Optional[str]:
    if blocked_streak >= MAX_CONSECUTIVE_BLOCKS:
        return "Waze blokuoja (HTTP 403)"
    if error_streak >= MAX_CONSECUTIVE_ERRORS:
        return f"{error_streak} klaidos iš eilės"
    return None


def sync_prices(conn: sqlite3.Connection, regions=None, fetch=fetch_tile,
                pause=http_util.polite_pause) -> dict[str, Any]:
    """Kiekvienas regionas ir plytelė – atskiras try/except; niekas netrinama.

    Saugikliai: po MAX_CONSECUTIVE_BLOCKS 403 arba MAX_CONSECUTIVE_ERRORS bet kokių
    klaidų iš eilės likusios plytelės/regionai praleidžiami. Persidengiančios
    plytelės (pvz. magistralė per miestą) neprašomos dar kartą, o venue
    apdorojamas tik vieną kartą per paleidimą.
    """
    started = db.utcnow_iso()
    targets = resolve_regions(regions)
    total = {"source": SOURCE, "regions": {}, "prices": 0, "venues": 0, "status": "error",
             "tiles_deduplicated": 0}
    blocked_streak = error_streak = 0
    first_request = True
    done_tiles: list = []
    seen_venues: set[str] = set()
    for name, bbox in targets.items():
        r_started = db.utcnow_iso()
        rstat = {"venues": 0, "prices": 0, "tiles_ok": 0, "tiles_err": 0, "skipped": 0,
                 "errors": []}
        reason = _abort_reason(blocked_streak, error_streak)
        if reason:
            rstat["errors"].append(f"praleista: {reason}")
            rstat["status"] = "error"
            total["regions"][name] = rstat
            db.safe_log_sync(conn, JOB, name, r_started, "error", message=rstat["errors"][0])
            continue
        for tile in split_bbox(bbox, TILE_MAX_DEG):
            reason = _abort_reason(blocked_streak, error_streak)
            if reason:
                rstat["errors"].append(f"likusios plytelės praleistos: {reason}")
                break
            if any(_bbox_contains(d, tile) for d in done_tiles):
                total["tiles_deduplicated"] += 1
                rstat["tiles_ok"] += 1
                continue
            if not first_request:
                pause()
            first_request = False
            try:
                data = fetch(tile)
                venues = [v for v in parse_waze_venues(data)
                          if in_bbox(v["lat"], v["lon"], bbox) and v["venue_id"] not in seen_venues]
                s = store_venues(conn, venues)
                conn.commit()
                seen_venues.update(v["venue_id"] for v in venues)
                done_tiles.append(tile)
                rstat["venues"] += s["venues"]
                rstat["prices"] += s["prices"]
                rstat["skipped"] += s["skipped"]
                rstat["tiles_ok"] += 1
                blocked_streak = error_streak = 0
            except Exception as exc:  # noqa: BLE001 – plytelės/regiono izoliacija
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                rstat["tiles_err"] += 1
                status = getattr(exc, "status", None)
                rstat["errors"].append(f"{tile}: {exc}")
                blocked_streak = blocked_streak + 1 if status == 403 else 0
                error_streak += 1
                log.warning("Waze %s plytelė %s: %s", name, tile, exc)
        if rstat["tiles_ok"] and not rstat["tiles_err"] and not rstat["skipped"]:
            rstat["status"] = "ok"
        elif rstat["tiles_ok"]:
            rstat["status"] = "partial"
        else:
            rstat["status"] = "error"
        msg = (f"{rstat['prices']} kainų, {rstat['venues']} degalinių; "
               f"plytelės ok={rstat['tiles_ok']} klaidos={rstat['tiles_err']}; "
               f"praleista įrašų={rstat['skipped']}")
        if rstat["errors"]:
            msg += "; " + rstat["errors"][0]
        db.safe_log_sync(conn, JOB, name, r_started, rstat["status"],
                         stations_count=rstat["venues"], prices_count=rstat["prices"],
                         message=msg)
        total["regions"][name] = rstat
        total["prices"] += rstat["prices"]
        total["venues"] += rstat["venues"]
    statuses = {r["status"] for r in total["regions"].values()}
    total["status"] = ("ok" if statuses == {"ok"} else
                       "error" if statuses <= {"error"} else "partial")
    total["started_at"] = started
    return total


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Waze degalinių kainų surinkimas")
    ap.add_argument("--region", action="append", help="regionas (pvz. vilnius); kartojamas")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    conn = db.get_connection()
    db.init_db(conn)
    res = sync_prices(conn, args.region)
    for name, r in res["regions"].items():
        print(f"[{name}] {r['status']}: kainų={r['prices']} degalinių={r['venues']} "
              f"plytelės ok={r['tiles_ok']} klaidos={r['tiles_err']}")
        for e in r["errors"][:3]:
            print("    ", e)
    print(f"Iš viso: status={res['status']} kainų={res['prices']}")
    return http_util.exit_code([res["status"]])


if __name__ == "__main__":
    raise SystemExit(main())
