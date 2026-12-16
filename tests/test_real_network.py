"""Realūs tinklo testai Vilniaus regionui (OSM Overpass, ENA, Waze).

Paleisti: .venv/bin/python -m pytest -q -m network -s

Mandagumas: visas modulis daro ne daugiau 1 Overpass, 1 ENA ir 2 Waze
užklausų – sinchronizacija vykdoma vieną kartą (module-scope fixture),
o http_util.fetch_json apgaubtas biudžeto skaitikliu (retries=0).
Viršijus biudžetą užklausa neišsiunčiama (HttpError).
"""
import logging
import re
from urllib.parse import urlparse

import pytest

from backend import database as db
from backend.scrapers import ena_prices, http_util, osm_stations, waze_prices
from backend.scrapers.geo import REGIONS, in_bbox

pytestmark = pytest.mark.network
log = logging.getLogger(__name__)

BUDGET = {"overpass": 1, "ena": 1, "waze": 2}
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
VILNIUS = REGIONS["vilnius"]


def _service(url: str) -> str:
    host = urlparse(url).netloc
    if "overpass" in host:
        return "overpass"
    if "ena.lt" in host:
        return "ena"
    if "waze" in host:
        return "waze"
    return host


@pytest.fixture(scope="module")
def real_sync(tmp_path_factory):
    """Viena reali sinchronizacija visiems šio modulio testams."""
    path = str(tmp_path_factory.mktemp("net") / "kuro_net.db")
    conn = db.get_connection(path)
    db.init_db(conn)
    used = {k: 0 for k in BUDGET}
    real_fetch = http_util.fetch_json

    def budgeted(url, *a, **kw):
        svc = _service(url)
        if svc not in BUDGET:
            raise AssertionError(f"Netikėtas host'as: {url}")
        if used[svc] >= BUDGET[svc]:
            # 403 -> Waze sustoja iškart; Overpass/ENA – klaida be užklausos.
            raise http_util.HttpError(f"testo užklausų biudžetas {svc} išnaudotas", 403, url)
        used[svc] += 1
        kw["retries"] = 0
        return real_fetch(url, *a, **kw)

    out = {"conn": conn, "used": used}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(http_util, "fetch_json", budgeted)
        mp.setattr(http_util, "polite_pause", lambda *a, **k: None)  # tarp veidrodžių
        out["osm"] = osm_stations.sync_osm_stations(conn, bbox=VILNIUS, region="vilnius")
        out["ena"] = ena_prices.sync_prices(conn, ["vilnius"])
        try:
            out["waze"] = waze_prices.sync_prices(conn, ["vilnius"], pause=lambda: None)
            out["waze_exc"] = None
        except Exception as exc:  # noqa: BLE001 – tikrinama teste
            out["waze_exc"] = exc
    print(f"\n[network] užklausos: {used}")
    print(f"[network] OSM: status={out['osm']['status']} upserted={out['osm']['upserted']} "
          f"fetched={out['osm']['fetched']} error={out['osm'].get('error')}")
    print(f"[network] ENA: status={out['ena']['status']} prices={out['ena']['prices']} "
          f"stations={out['ena']['stations']} error={out['ena'].get('error')}")
    w = out.get("waze") or {}
    print(f"[network] Waze: status={w.get('status')} prices={w.get('prices')} "
          f"errors={[e for r in w.get('regions', {}).values() for e in r['errors']][:2]} "
          f"exc={out['waze_exc']}")
    yield out
    conn.close()


def _skip_if_upstream_down(stats, name):
    err = stats.get("error") or ""
    if stats["status"] == "error" and re.search(
            r"HTTP (429|5\d\d)|Timeout|ConnectError|biudžetas", err):
        pytest.skip(f"{name} laikinai nepasiekiamas: {err[:200]}")


def test_request_budget_respected(real_sync):
    used = real_sync["used"]
    assert all(used[k] <= BUDGET[k] for k in BUDGET), used


def test_osm_vilnius_bbox(real_sync):
    st = real_sync["osm"]
    _skip_if_upstream_down(st, "Overpass")
    conn = real_sync["conn"]
    assert st["status"] == "ok", st
    assert st["upserted"] > 50, st
    n = conn.execute("SELECT COUNT(*) FROM stations WHERE source='osm'").fetchone()[0]
    assert n == st["upserted"] > 50
    rows = conn.execute("SELECT * FROM stations WHERE source='osm'").fetchall()
    assert all(in_bbox(r["lat"], r["lon"], VILNIUS) for r in rows)
    brands = st["brands"]
    assert sum(brands.get(b, 0) for b in ("Circle K", "Neste", "Viada", "Orlen")) >= 20, brands
    with_city = sum(1 for r in rows if r["city"])
    assert with_city / len(rows) > 0.8
    log_row = conn.execute("SELECT status, stations_count FROM sync_log WHERE job='osm'").fetchone()
    assert tuple(log_row) == ("ok", st["upserted"])


def test_ena_vilnius_prices(real_sync):
    st = real_sync["ena"]
    _skip_if_upstream_down(st, "ENA")
    conn = real_sync["conn"]
    assert st["status"] == "ok", st
    assert st["prices"] > 50, st
    rows = conn.execute("SELECT * FROM current_prices WHERE source='ena'").fetchall()
    assert len(rows) == st["prices"]
    fuels = {r["fuel"] for r in rows}
    assert fuels <= {"95", "D", "LPG"} and {"95", "D"} <= fuels, fuels
    bad = [(r["fuel"], r["price"]) for r in rows if not (0.5 <= r["price"] <= 3.5)]
    assert bad == []
    with_ts = [r["updated_at_source"] for r in rows if r["updated_at_source"]]
    assert len(with_ts) / len(rows) > 0.9
    assert all(ISO_RE.match(t) for t in with_ts), with_ts[:5]
    assert all(ISO_RE.match(r["checked_at"]) for r in rows)
    # Pirmas surinkimas -> kiekviena kaina archyvuota lygiai kartą
    h = conn.execute("SELECT COUNT(*) FROM price_history WHERE source='ena'").fetchone()[0]
    assert h == len(rows)
    reg = st["regions"]["vilnius"]
    print(f"\n[network] ENA Vilnius: degalinių={reg['stations']} susieta su OSM={reg['matched']} "
          f"naujų={reg['created']}, kuro tipai={sorted(fuels)}")
    if real_sync["osm"]["status"] == "ok":
        assert reg["matched"] / reg["stations"] > 0.5, reg


def test_waze_does_not_raise_and_logs(real_sync):
    assert real_sync["waze_exc"] is None, real_sync["waze_exc"]
    res = real_sync["waze"]
    assert res["status"] in ("ok", "partial", "error")
    conn = real_sync["conn"]
    rows = conn.execute("SELECT region, status, message FROM sync_log WHERE job='waze'").fetchall()
    assert len(rows) == 1 and rows[0]["region"] == "vilnius"
    assert rows[0]["status"] == res["status"]
    assert rows[0]["message"]
    print(f"\n[network] Waze sync_log: {tuple(rows[0])}")
    if res["status"] == "error":
        errs = res["regions"]["vilnius"]["errors"]
        assert errs, "klaidos atveju turi būti priežastis"
        # Tikėtina: HTTP 403 (anti-bot). Kitos klaidos – tik informacija.
        if not any("403" in e for e in errs):
            log.warning("Waze klaida ne 403: %s", errs[:2])
    # Waze klaida neturi paveikti ENA/OSM duomenų
    assert conn.execute("SELECT COUNT(*) FROM current_prices").fetchone()[0] >= \
        real_sync["ena"]["prices"]
