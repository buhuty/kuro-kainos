"""Lietuvos degalinių surinkimas iš OpenStreetMap (Overpass API).

CLI:
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.osm_stations --region vilnius
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.osm_stations          # visa LT

Klaidos atveju niekas netrinama – tik įrašoma į sync_log.
"""
from __future__ import annotations

import argparse
import collections
import logging
import sqlite3
from typing import Any, Optional

from backend import database as db
from backend.scrapers import http_util
from backend.scrapers.geo import (LT_BBOX, Bbox, in_bbox, nearest_city, normalize_brand,
                                  resolve_regions)

log = logging.getLogger(__name__)

JOB = "osm"
SOURCE = "osm"
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
OVERPASS_TIMEOUT_S = 120

COUNTRY_QUERY = (
    f'[out:json][timeout:{OVERPASS_TIMEOUT_S}];'
    'area["ISO3166-1"="LT"][admin_level=2]->.lt;'
    'nwr["amenity"="fuel"](area.lt);'
    'out center tags;'
)


def bbox_query(bbox: Bbox) -> str:
    s, w, n, e = (float(x) for x in bbox)
    return (f'[out:json][timeout:{OVERPASS_TIMEOUT_S}];'
            f'nwr["amenity"="fuel"]({s},{w},{n},{e});'
            'out center tags;')


def fetch_overpass(query: str, mirrors=OVERPASS_MIRRORS) -> dict:
    """Užklausa per veidrodžius iš eilės; grąžina pirmą sėkmingą JSON."""
    errors = []
    for i, url in enumerate(mirrors):
        if i:
            http_util.polite_pause(3, 5)
        try:
            data = http_util.fetch_json(url, data={"data": query},
                                        timeout=OVERPASS_TIMEOUT_S + 30, retries=1)
            if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
                raise http_util.HttpError("Overpass atsakyme nėra 'elements'", None, url)
            remark = data.get("remark") or ""
            if "runtime error" in remark.lower() and not data["elements"]:
                raise http_util.HttpError(f"Overpass: {remark[:200]}", None, url)
            return data
        except http_util.HttpError as exc:
            log.warning("Overpass veidrodis %s nepavyko: %s", url, exc)
            errors.append(f"{url}: {exc}")
    raise http_util.HttpError("Visi Overpass veidrodžiai nepavyko: " + " | ".join(errors))


def _address(tags: dict) -> Optional[str]:
    street = (tags.get("addr:street") or tags.get("addr:place") or "").strip()
    number = (tags.get("addr:housenumber") or "").strip()
    addr = " ".join(x for x in (street, number) if x)
    return addr or None


def parse_osm_elements(data: dict) -> list[dict]:
    """Overpass JSON -> degalinių sąrašas (be DB). Praleidžia privačias / be koordinačių."""
    out = []
    for el in data.get("elements", []):
        if not isinstance(el, dict):
            continue
        el_type, el_id = el.get("type"), el.get("id")
        if el_type not in ("node", "way", "relation") or el_id is None or isinstance(el_id, bool):
            continue
        tags = el.get("tags")
        if not isinstance(tags, dict) or tags.get("amenity") != "fuel":
            continue
        if (tags.get("access") or "").lower() in ("private", "no"):
            continue
        if el_type == "node":
            lat, lon = el.get("lat"), el.get("lon")
        else:
            c = el.get("center") if isinstance(el.get("center"), dict) else {}
            lat, lon = c.get("lat"), c.get("lon")
        if isinstance(lat, bool) or isinstance(lon, bool):
            continue
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if not in_bbox(lat, lon, LT_BBOX):  # tik Lietuva (ir atmeta NaN)
            continue
        tags = {k: v for k, v in tags.items() if isinstance(v, str)}
        brand = normalize_brand(tags)
        city = (tags.get("addr:city") or "").strip() or None
        if city is None and not tags.get("addr:street"):
            city = (tags.get("addr:place") or "").strip() or None
        if city is None:
            city = nearest_city(lat, lon)
        name = (tags.get("name") or tags.get("brand") or "").strip() or brand
        out.append({
            "osm_id": f"{el_type}/{el_id}",
            "name": name[:120],
            "brand": brand,
            "address": _address(tags),
            "city": city,
            "lat": lat,
            "lon": lon,
        })
    return out


def sync_osm_stations(conn: sqlite3.Connection, bbox: Optional[Bbox] = None,
                      region: Optional[str] = None) -> dict[str, Any]:
    """Atsisiunčia ir upsert'ina degalines. Grąžina statistiką; nieko netrina."""
    started = db.utcnow_iso()
    region_label = region or ("bbox" if bbox else "LT")
    stats: dict[str, Any] = {"region": region_label, "fetched": 0, "upserted": 0,
                             "skipped": 0, "status": "error", "brands": {}}
    try:
        query = bbox_query(bbox) if bbox else COUNTRY_QUERY
        data = fetch_overpass(query)
        raw_count = len(data.get("elements", []))
        stations = parse_osm_elements(data)
        stats["fetched"] = raw_count
        stats["skipped"] = raw_count - len(stations)
        brands = collections.Counter()
        for st in stations:
            try:
                db.upsert_station(conn, st["osm_id"], st["name"], st["brand"],
                                  st["address"], st["city"], st["lat"], st["lon"],
                                  source=SOURCE)
                stats["upserted"] += 1
                brands[st["brand"]] += 1
            except (sqlite3.Error, ValueError) as exc:
                log.warning("Nepavyko įrašyti %s: %s", st["osm_id"], exc)
                stats["skipped"] += 1
        conn.commit()
        stats["brands"] = dict(brands.most_common())
        # 0 degalinių – beveik visada Overpass/užklausos problema, ne realybė.
        if stats["upserted"] == 0:
            stats["status"] = "error"
        elif stats["skipped"] and stats["upserted"] < raw_count // 2:
            stats["status"] = "partial"
        else:
            stats["status"] = "ok"
        msg = f"{stats['upserted']} degalinių iš {raw_count} OSM elementų"
        db.safe_log_sync(conn, JOB, region_label, started, stats["status"],
                    stations_count=stats["upserted"], message=msg)
    except Exception as exc:  # noqa: BLE001 – fallback: žurnalas, ne kritimas
        conn.rollback()
        stats["error"] = str(exc)
        log.error("OSM sinchronizacija nepavyko: %s", exc)
        db.safe_log_sync(conn, JOB, region_label, started, "error", message=str(exc))
    return stats


def sync_regions(conn: sqlite3.Connection, regions=None) -> list[dict]:
    """None -> visa LT viena užklausa; kitaip po vieną užklausą regionui."""
    if regions is None:
        return [sync_osm_stations(conn)]
    results = []
    for i, (name, bbox) in enumerate(resolve_regions(regions).items()):
        if i:
            http_util.polite_pause(3, 5)
        results.append(sync_osm_stations(conn, bbox=bbox, region=name))
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="OSM degalinių sinchronizacija")
    ap.add_argument("--region", action="append",
                    help="regionas (pvz. vilnius); galima kartoti. Be jo – visa LT")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    conn = db.get_connection()
    db.init_db(conn)
    results = sync_regions(conn, args.region)
    for r in results:
        print(f"[{r['region']}] status={r['status']} įrašyta={r['upserted']} "
              f"praleista={r['skipped']}" + (f" klaida={r['error']}" if r.get("error") else ""))
        for brand, n in list(r["brands"].items())[:25]:
            print(f"    {brand:<20} {n}")
    total = conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
    print(f"Iš viso degalinių DB: {total}")
    return http_util.exit_code([r["status"] for r in results])


if __name__ == "__main__":
    raise SystemExit(main())
