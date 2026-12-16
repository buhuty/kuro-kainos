"""Oficialios degalų kainos iš Lietuvos energetikos agentūros (ENA / LEA).

Šaltinis: viešas ENA degalų kainų žemėlapio API
    https://api-degalukainos.ena.lt/api/v1/public/prices/latest
(tą patį naudoja https://degalukainos.ena.lt/). Viena užklausa grąžina visas
LT degalines (~760) su koordinatėmis, adresu, savivaldybe ir 95 / dyzelino / SND
kainomis bei pateikimo laiku (`submitted_at`, Lietuvos vietos laikas).
ENA kiekvieną darbo dieną surenka 10 val. kainas iš visų degalinių; dalis
įmonių savanoriškai teikia kainas realiuoju laiku. Kainos – be lojalumo nuolaidų.
Serveris skelbia `x-ratelimit-limit: 60` (per min.) ir `cache-control: max-age=300`
– mes darome 1 užklausą per sinchronizaciją.

Sąsaja tokia pati kaip waze_prices: `sync_prices(conn, regions=None) -> stats`.

CLI:
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.ena_prices --region vilnius
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import math
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from backend import database as db
from backend.scrapers import http_util
from backend.scrapers.geo import (LT_BBOX, in_bbox, match_station, nearest_city,
                                  normalize_brand, resolve_regions)

log = logging.getLogger(__name__)

JOB = "ena"
SOURCE = "ena"
ENA_URL = "https://api-degalukainos.ena.lt/api/v1/public/prices/latest"
ENA_HEADERS = {"Referer": "https://degalukainos.ena.lt/"}
LT_TZ = ZoneInfo("Europe/Vilnius")
PRICE_MIN, PRICE_MAX = 0.30, 5.00

FUEL_MAP = {
    "benzinas_95": "95", "benzinas95": "95", "a95": "95",
    "benzinas_98": "98", "benzinas98": "98", "a98": "98",
    "dyzelinas": "D", "dyzelinas_d": "D",
    "snd": "LPG", "dujos": "LPG",
}
_POSTCODE = re.compile(r"^(LT-?)?\d{5}$", re.I)


def local_to_utc_iso(value: Any) -> Optional[str]:
    """'2026-12-15 10:00:00' (Europe/Vilnius) -> '2026-12-15T08:00:00Z'."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LT_TZ)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def split_address(address: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """'Vilnius, Juodasis kl. 32, 11307' -> ('Vilnius', 'Juodasis kl. 32')."""
    if not address:
        return None, None
    parts = [p.strip() for p in str(address).split(",") if p.strip()]
    parts = [p for p in parts if not _POSTCODE.match(p)]
    if not parts:
        return None, None
    if len(parts) == 1:
        return None, parts[0][:200]
    return parts[0][:80], ", ".join(parts[1:])[:200]


def station_key(company: str, address: str, lat: float, lon: float) -> str:
    raw = f"{company}|{address}|{round(lat, 4)}|{round(lon, 4)}".lower()
    return "ena/" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _parse_price(fuel_raw: Any, p: Any) -> Optional[dict]:
    fuel = FUEL_MAP.get(str(fuel_raw).lower())
    if fuel is None or not isinstance(p, dict):
        return None
    raw = p.get("price")
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or not (PRICE_MIN <= price <= PRICE_MAX):
        return None
    return {"fuel": fuel, "price": round(price, 3),
            "updated_at_source": local_to_utc_iso(p.get("submitted_at"))}


def _parse_row(x: Any) -> Optional[dict]:
    if not isinstance(x, dict):
        return None
    lat_raw, lon_raw = x.get("latitude"), x.get("longitude")
    if isinstance(lat_raw, bool) or isinstance(lon_raw, bool):
        return None
    try:
        lat, lon = float(lat_raw), float(lon_raw)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon) and in_bbox(lat, lon, LT_BBOX)):
        return None
    company_obj = x.get("company")
    company = company_obj.get("name") if isinstance(company_obj, dict) else None
    company = company.strip() if isinstance(company, str) else ""
    name = x.get("gas_station_name")
    name = name.strip() if isinstance(name, str) else ""
    address = x.get("address") if isinstance(x.get("address"), str) else None
    city, street = split_address(address)
    raw_prices = x.get("prices")
    prices = []
    if isinstance(raw_prices, dict):
        for fuel_raw, p in raw_prices.items():
            parsed = _parse_price(fuel_raw, p)
            if parsed:
                prices.append(parsed)
    municipality = x.get("municipality")
    return {
        "key": station_key(company, address or "", lat, lon),
        "name": (name or company)[:120] or None,
        "brand": normalize_brand({"brand": name, "operator": company}),
        "lat": lat, "lon": lon,
        "address": street,
        "city": city or nearest_city(lat, lon),
        "municipality": municipality if isinstance(municipality, str) else None,
        "prices": prices,
    }


def parse_ena(data: Any) -> list[dict]:
    """ENA JSON -> [{key, name, brand, lat, lon, address, city, prices}].

    Kiekviena eilutė parsinama atskirai – viena bloga eilutė nenutraukia kitų.
    """
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("ENA atsakyme nėra 'data' sąrašo")
    out = []
    for x in rows:
        try:
            parsed = _parse_row(x)
        except (TypeError, AttributeError, ValueError) as exc:
            log.warning("ENA eilutė praleista: %s", exc)
            continue
        if parsed is not None:
            out.append(parsed)
    return out


def _resolve_station(conn: sqlite3.Connection, s: dict, st: dict) -> int:
    row = conn.execute("SELECT id FROM stations WHERE osm_id = ?", (s["key"],)).fetchone()
    if row is not None:
        st["matched"] += 1  # anksčiau sukurta ENA degalinė
        return row["id"]
    near = match_station(conn, s["lat"], s["lon"], s["brand"], max_m=150)
    if near is not None:
        st["matched"] += 1
        # Papildom trūkstamą miestą/adresą (nieko neperrašom).
        conn.execute(
            "UPDATE stations SET city = COALESCE(city, ?), address = COALESCE(address, ?) "
            "WHERE id = ?", (s["city"], s["address"], near["id"]))
        return near["id"]
    station_id = db.upsert_station(conn, s["key"], s["name"], s["brand"],
                                   s["address"], s["city"], s["lat"], s["lon"],
                                   source=SOURCE)
    st["created"] += 1
    return station_id


def store_stations(conn: sqlite3.Connection, stations: list[dict]) -> dict:
    """Įrašo degalines ir kainas; vienos degalinės/kainos klaida tik praleidžiama."""
    st = {"stations": 0, "matched": 0, "created": 0, "prices": 0, "changed": 0,
          "stale": 0, "skipped": 0}
    for s in stations:
        st["stations"] += 1
        try:
            station_id = _resolve_station(conn, s, st)
        except (sqlite3.Error, ValueError) as exc:
            log.warning("ENA degalinė %s praleista: %s", s.get("key"), exc)
            st["skipped"] += 1
            continue
        for p in s["prices"]:
            try:
                res = db.upsert_price(conn, station_id, p["fuel"], p["price"],
                                      p["updated_at_source"], SOURCE)
            except (sqlite3.Error, ValueError) as exc:
                log.warning("ENA kaina %s/%s praleista: %s", s.get("key"), p.get("fuel"), exc)
                st["skipped"] += 1
                continue
            st["prices"] += 1
            if res in ("new", "changed"):
                st["changed"] += 1
            elif res == "stale":
                st["stale"] += 1
    return st


def fetch_latest() -> Any:
    return http_util.fetch_json(ENA_URL, headers=ENA_HEADERS, timeout=60, retries=3)


def sync_prices(conn: sqlite3.Connection, regions=None, fetch=fetch_latest) -> dict[str, Any]:
    """Viena užklausa visai LT; `regions` – filtras pagal bbox (None = visa LT).

    Klaidos atveju niekas netrinama; kiekvienas regionas įrašomas atskirai,
    vieno regiono DB klaida nenutraukia kitų.
    """
    started = db.utcnow_iso()
    total: dict[str, Any] = {"source": SOURCE, "regions": {}, "prices": 0, "stations": 0,
                             "status": "error"}
    try:
        stations = parse_ena(fetch())
    except Exception as exc:  # noqa: BLE001
        total["error"] = str(exc)
        log.error("ENA parsisiuntimas nepavyko: %s", exc)
        db.safe_log_sync(conn, JOB, "LT" if regions is None else ",".join(resolve_regions(regions)),
                    started, "error", message=f"ENA: {exc}")
        return total

    targets = {"LT": LT_BBOX} if regions is None else resolve_regions(regions)
    done: set[str] = set()
    for name, bbox in targets.items():
        r_started = db.utcnow_iso()
        subset = [s for s in stations if s["key"] not in done and in_bbox(s["lat"], s["lon"], bbox)]
        try:
            res = store_stations(conn, subset)
            conn.commit()
            done.update(s["key"] for s in subset)
            res["status"] = "ok" if res["prices"] and not res["skipped"] else "partial"
            msg = (f"{res['prices']} kainų ({res['changed']} naujų/pakitusių, "
                   f"{res['stale']} senesnių praleista), {res['stations']} degalinių: "
                   f"susieta {res['matched']}, nauja {res['created']}, klaidų {res['skipped']}")
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            res = {"stations": len(subset), "prices": 0, "status": "error", "error": str(exc)}
            msg = f"DB klaida: {exc}"
            log.error("ENA %s: %s", name, exc)
        db.safe_log_sync(conn, JOB, name, r_started, res["status"],
                    stations_count=res["stations"], prices_count=res["prices"], message=msg)
        total["regions"][name] = res
        total["prices"] += res["prices"]
        total["stations"] += res["stations"]
    statuses = {r["status"] for r in total["regions"].values()}
    total["status"] = ("ok" if statuses == {"ok"} else
                       "error" if statuses <= {"error"} else "partial")
    return total


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ENA (LEA) oficialių degalų kainų surinkimas")
    ap.add_argument("--region", action="append", help="regionas (pvz. vilnius); be jo – visa LT")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    conn = db.get_connection()
    db.init_db(conn)
    res = sync_prices(conn, args.region)
    for name, r in res["regions"].items():
        print(f"[{name}] {r['status']}: {r}")
    if res.get("error"):
        print("Klaida:", res["error"])
    print(f"Iš viso: status={res['status']} kainų={res['prices']} degalinių={res['stations']}")
    return http_util.exit_code([res["status"]])


if __name__ == "__main__":
    raise SystemExit(main())
