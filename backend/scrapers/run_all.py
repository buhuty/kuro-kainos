"""Visų surinkėjų paleidimas (naudoja APScheduler kas 2 val.).

    sync_all(conn, regions=None, sources=None) -> dict

1. OSM degalinės – tik jei stočių DB tuščia arba paskutinė sėkminga OSM
   sinchronizacija senesnė nei 7 d. (Overpass taupymas).
2. Kainos – iš šaltinių sąrašo `sources` arba aplinkos kintamojo
   `KURO_PRICE_SOURCES` (kableliais, numatyta "ena"). Galimi: ena, waze.
   Waze numatytai išjungtas, nes jo API grąžina 403 (žr. waze_prices.py).
3. EV stotelės (AB „Via Lietuva“) – tik pilnam LT paleidimui (be `regions`), po
   degalų kainų, savo izoliuotame try/except; EV klaida NEkeičia degalų išėjimo
   kodo (rezultate `ev` laukas). Išjungti: `KURO_EV_SYNC=0` arba `sync_all(ev=False)`.
Kiekvienas žingsnis izoliuotas – vieno klaida nenutraukia kitų.

CLI:
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.run_all [--region vilnius] [--source ena]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from backend import database as db
from backend.scrapers import ena_prices, ev_vialietuva, osm_stations, waze_prices

log = logging.getLogger(__name__)

OSM_MAX_AGE = timedelta(days=7)
PRICE_SOURCES = {"ena": ena_prices.sync_prices, "waze": waze_prices.sync_prices}
DEFAULT_SOURCES = "ena"


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def osm_needs_refresh(conn: sqlite3.Connection, now: Optional[datetime] = None) -> bool:
    count = conn.execute("SELECT COUNT(*) FROM stations WHERE source = 'osm'").fetchone()[0]
    if count == 0:
        return True
    # Lemia visos LT (region='LT') paleidimas; jei tokio niekada nebuvo
    # (pvz. tik regioniniai paleidimai) – bet kuris sėkmingas OSM paleidimas.
    last_raw = None
    for region_filter in ("AND region = 'LT'", ""):
        row = conn.execute(
            "SELECT MAX(finished_at) FROM sync_log WHERE job = ? "
            f"AND status IN ('ok', 'partial') {region_filter}",
            (osm_stations.JOB,)).fetchone()
        if row and row[0]:
            last_raw = row[0]
            break
    last = _parse_iso(last_raw)
    now = now or datetime.now(timezone.utc)
    return last is None or now - last > OSM_MAX_AGE


def _split_sources(sources) -> list[str]:
    if isinstance(sources, str):
        sources = sources.split(",")
    return [s.strip().lower() for s in sources if isinstance(s, str) and s.strip()]


def configured_sources(sources=None) -> list[str]:
    """Aiškiai paduoti šaltiniai: nežinomas -> ValueError.

    Iš aplinkos kintamojo KURO_PRICE_SOURCES: klaida tik žurnaluojama ir
    naudojamas numatytasis ('ena'), kad planuoklis nesustotų.
    """
    if sources is not None:
        out = _split_sources(sources)
        unknown = [s for s in out if s not in PRICE_SOURCES]
        if unknown:
            raise ValueError(f"Nežinomi šaltiniai: {unknown}; galimi: {list(PRICE_SOURCES)}")
        return out
    env = os.environ.get("KURO_PRICE_SOURCES")
    if env is None:
        return _split_sources(DEFAULT_SOURCES)
    out = _split_sources(env)
    unknown = [s for s in out if s not in PRICE_SOURCES]
    if unknown or not out:
        log.error("KURO_PRICE_SOURCES=%r netinkamas (nežinomi: %s) – naudojamas %r",
                  env, unknown, DEFAULT_SOURCES)
        return _split_sources(DEFAULT_SOURCES)
    return out


def ev_enabled(ev: Optional[bool] = None) -> bool:
    if ev is not None:
        return bool(ev)
    return os.environ.get("KURO_EV_SYNC", "1").strip().lower() not in ("0", "false", "no", "off")


def sync_all(conn: sqlite3.Connection, regions=None, sources=None,
             ev: Optional[bool] = None) -> dict[str, Any]:
    result: dict[str, Any] = {"osm": None, "prices": {}}
    try:
        if osm_needs_refresh(conn):
            result["osm"] = osm_stations.sync_regions(conn, regions)
        else:
            result["osm"] = "skipped (šviežia)"
    except Exception as exc:  # noqa: BLE001
        log.error("OSM žingsnis nepavyko: %s", exc)
        result["osm"] = {"status": "error", "error": str(exc)}
    for name in configured_sources(sources):
        try:
            result["prices"][name] = PRICE_SOURCES[name](conn, regions)
        except Exception as exc:  # noqa: BLE001
            log.error("Kainų šaltinis %s nepavyko: %s", name, exc)
            result["prices"][name] = {"status": "error", "error": str(exc)}
    # EV stotelės (nacionalinis šaltinis – tik pilnam LT paleidimui). Visiškai izoliuota.
    if not regions and ev_enabled(ev):
        try:
            result["ev"] = ev_vialietuva.sync_ev(conn)
        except Exception as exc:  # noqa: BLE001
            log.error("EV žingsnis nepavyko: %s", exc)
            result["ev"] = {"status": "error", "error": str(exc)}
    # Kasdienė LT statistika (tik pilnam LT sinchronizavimui, kad regioninis testas neiškreiptų LT min/max).
    if not regions:
        try:
            stats = db.record_daily_stats(conn)
            result["daily_stats"] = {f: {"min": v["min_price"], "avg": v["avg_price"], "max": v["max_price"], "n": v["station_count"]} for f, v in stats.items()}
        except Exception as exc:  # noqa: BLE001
            log.error("Nepavyko užfiksuoti daily_stats: %s", exc)
        try:
            from backend import maintenance
            try:
                keep = int(os.environ.get("KURO_HISTORY_KEEP_DAYS", maintenance.DEFAULT_HISTORY_KEEP_DAYS))
            except ValueError:
                keep = maintenance.DEFAULT_HISTORY_KEEP_DAYS
                log.warning("Netinkama KURO_HISTORY_KEEP_DAYS reikšmė – naudojama numatytoji %d", keep)
            pruned = maintenance.prune_old_history(conn, keep_days=max(30, keep))
            if pruned:
                log.info("Išvalyta senų price_history įrašų (> %d d.): %d", max(30, keep), pruned)
        except Exception as exc:  # noqa: BLE001
            log.error("Nepavyko išvalyti senos price_history: %s", exc)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="OSM + kainų sinchronizacija")
    ap.add_argument("--region", action="append")
    ap.add_argument("--source", action="append", help="ena / waze (kartojamas)")
    ap.add_argument("--no-ev", action="store_true", help="neleisti EV stotelių sinchronizavimo")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    conn = db.get_connection()
    db.init_db(conn)
    res = sync_all(conn, args.region, args.source, ev=False if args.no_ev else None)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str)[:4000])
    return exit_code_for(res)


def exit_code_for(res: dict) -> int:
    """0 – viskas ok, 1 – viskas nepavyko, 2 – dalinai."""
    from backend.scrapers.http_util import exit_code

    statuses = []
    osm = res.get("osm")
    if isinstance(osm, list):
        statuses += [r.get("status") for r in osm if isinstance(r, dict)]
    elif isinstance(osm, dict):
        statuses.append(osm.get("status"))
    statuses += [r.get("status") for r in res.get("prices", {}).values() if isinstance(r, dict)]
    return exit_code(statuses)


if __name__ == "__main__":
    raise SystemExit(main())
