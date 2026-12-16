"""Papildomi (nepriklausomi) API testai: kraštiniai atvejai, fallback, NaN/Infinity JSON.

Be tinklo. Produkcinis kodas nekeičiamas – testai dengia elgseną, kurios
`test_api.py` netikrina.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import database as db
from backend import freshness
from backend import geocode as geo
from backend import main
from backend.scrapers import run_all

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
VILNIUS = (54.6872, 25.2797)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(**kw) -> str:
    return iso(NOW - timedelta(**kw))


def _no_constants(name):
    raise ValueError(f"JSON atsakyme rasta neleistina konstanta: {name}")


def strict_json(resp):
    """json.loads, kuris meta klaidą sutikęs NaN / Infinity / -Infinity."""
    return json.loads(resp.content, parse_constant=_no_constants)


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "extra.db")
    monkeypatch.setenv("KURO_DB_PATH", path)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("KURO_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("KURO_SYNC_INTERVAL_H", raising=False)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    return path


@pytest.fixture
def conn(db_path):
    c = db.get_connection(db_path)
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture
def client(db_path):
    # loopback klientas: POST /api/refresh be tokeno leidžiamas tik iš 127.0.0.1 / ::1
    with TestClient(main.create_app(), client=("127.0.0.1", 50000)) as c:
        yield c


def add_station(conn, key, name, city, lat, lon, brand="Test"):
    sid = db.upsert_station(conn, key, name, brand, "Testo g. 1", city, lat, lon)
    conn.commit()
    return sid


def add_price(conn, sid, fuel, price, updated=None, prev=None, checked=None):
    conn.execute(
        "INSERT INTO current_prices (station_id, fuel, price, prev_price, updated_at_source, "
        "checked_at, source) VALUES (?, ?, ?, ?, ?, ?, 'ena')",
        (sid, fuel, price, prev, updated, checked or iso(NOW)))
    conn.commit()


def add_history(conn, sid, fuel, price, when):
    conn.execute("INSERT INTO price_history (station_id, fuel, price, recorded_at, source) "
                 "VALUES (?, ?, ?, ?, 'ena')", (sid, fuel, price, when))
    conn.commit()


@pytest.fixture
def seeded(conn):
    ids = {
        "A": add_station(conn, "node/1", "A arti", "Vilnius", 54.6880, 25.2800),
        "B": add_station(conn, "node/2", "B toliau", "Vilnius", 54.7000, 25.2900),
        "C": add_station(conn, "node/3", "C toliausiai", "Vilnius", 54.7200, 25.3000),
        "D": add_station(conn, "node/4", "D be kainos", "Vilnius", 54.6890, 25.2810),
    }
    add_price(conn, ids["A"], "D", 1.999, ago(hours=30), prev=1.969)   # +0.03, aging
    add_price(conn, ids["B"], "D", 1.999, ago(minutes=35), prev=1.999)  # 0.0, fresh
    add_price(conn, ids["C"], "D", 1.899, ago(days=8))                  # stale
    add_price(conn, ids["A"], "95", 1.749, ago(minutes=5))
    add_price(conn, ids["A"], "98", 1.899, ago(days=2))
    add_price(conn, ids["A"], "LPG", 0.849, ago(hours=1))
    add_history(conn, ids["A"], "D", 2.049, ago(days=10))
    add_history(conn, ids["A"], "D", 1.969, ago(days=3))
    add_history(conn, ids["A"], "D", 1.999, ago(hours=30))
    return ids


# --------------------------------------------------------------------------
# Šviežumas: papildomi slenksčiai ir tekstai
# --------------------------------------------------------------------------
@pytest.mark.parametrize("delta,status,text", [
    (timedelta(minutes=59), "fresh", "atnaujinta prieš 59 min."),
    (timedelta(minutes=60), "fresh", "atnaujinta prieš 1 val."),
    (timedelta(hours=24), "aging", "atnaujinta prieš 1 d."),
    (timedelta(hours=47, minutes=59), "aging", "atnaujinta prieš 1 d."),
    (timedelta(hours=72), "aging", "atnaujinta prieš 3 d."),
    (timedelta(hours=72, minutes=1), "stale", "atnaujinta prieš 3 d."),
    (timedelta(days=4), "stale", "atnaujinta prieš 4 d."),
    (timedelta(days=365), "stale", "atnaujinta prieš 365 d."),
])
def test_freshness_boundaries_and_text(delta, status, text):
    d = freshness.describe(iso(NOW - delta), now=NOW)
    assert d["freshness"] == status and d["freshness_text"] == text


def test_freshness_unknown_text():
    assert freshness.describe(None, now=NOW)["freshness_text"] == "atnaujinimo laikas nežinomas"
    assert freshness.describe("2026-12-16 10:00:00", now=NOW)["freshness"] == "stale"


def test_price_diff_positive_zero_and_rounding():
    base = {"fuel": "D", "updated_at_source": ago(minutes=1), "checked_at": iso(NOW),
            "source": "ena"}
    up = freshness.price_object(dict(base, price=1.999, prev_price=1.969), NOW)
    assert up["price_diff"] == 0.03
    same = freshness.price_object(dict(base, price=1.999, prev_price=1.999), NOW)
    assert same["price_diff"] == 0.0
    # slankiojo kablelio triukšmas neišlenda (pvz. 0.1+0.2 tipo klaidos)
    fp = freshness.price_object(dict(base, price=2.3, prev_price=2.1), NOW)
    assert fp["price_diff"] == 0.2


# --------------------------------------------------------------------------
# /api/nearby papildomai
# --------------------------------------------------------------------------
def test_nearby_price_diff_and_freshness_in_api(client, seeded):
    r = client.get("/api/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D"})
    by = {s["id"]: s["selected_price"] for s in strict_json(r)["stations"]}
    assert by[seeded["A"]]["price_diff"] == 0.03 and by[seeded["A"]]["freshness"] == "aging"
    assert by[seeded["A"]]["freshness_text"] == "atnaujinta prieš 1 d."
    assert by[seeded["B"]]["price_diff"] == 0.0
    assert by[seeded["B"]]["freshness_text"] == "atnaujinta prieš 35 min."
    assert by[seeded["C"]]["freshness"] == "stale"
    assert by[seeded["C"]]["freshness_text"] == "atnaujinta prieš 8 d."
    assert by[seeded["C"]]["price_diff"] is None
    assert by[seeded["D"]] is None


def test_nearby_price_tie_broken_by_distance(client, seeded):
    r = strict_json(client.get("/api/nearby", params={
        "lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D", "sort": "price"}))
    ids = [s["id"] for s in r["stations"]]
    # C pigiausia; A ir B vienoda kaina -> arčiau esanti A pirma; D be kainos gale
    assert ids == [seeded["C"], seeded["A"], seeded["B"], seeded["D"]]


def test_nearby_sort_updated_unknown_time_after_known(client, conn, seeded):
    sid = add_station(conn, "node/9", "Be laiko", "Vilnius", 54.6875, 25.2798)
    add_price(conn, sid, "D", 1.5, updated="blogas-laikas")
    r = strict_json(client.get("/api/nearby", params={
        "lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D", "sort": "updated"}))
    ids = [s["id"] for s in r["stations"]]
    assert ids == [seeded["B"], seeded["A"], seeded["C"], sid, seeded["D"]]
    bad = r["stations"][3]["selected_price"]
    assert bad["age_minutes"] is None and bad["freshness"] == "stale"


def test_nearby_sort_distance_includes_unpriced_in_order(client, seeded):
    r = strict_json(client.get("/api/nearby", params={
        "lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D", "sort": "distance"}))
    assert [s["id"] for s in r["stations"]] == [seeded["A"], seeded["D"], seeded["B"],
                                                 seeded["C"]]


def test_nearby_limit_keeps_total_and_priced(client, seeded):
    r = strict_json(client.get("/api/nearby", params={
        "lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D", "limit": 2}))
    assert r["count"] == 2 and len(r["stations"]) == 2
    assert r["total"] == 4 and r["priced"] == 3


def test_nearby_default_params(client, seeded):
    r = strict_json(client.get("/api/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1]}))
    assert r["fuel"] == "D" and r["sort"] == "price" and r["radius_km"] == 5.0
    assert r["generated_at"] == iso(NOW)


@pytest.mark.parametrize("q", ["lat=nan&lon=25", "lat=54&lon=inf", "lat=54&lon=-inf",
                               "lat=54&lon=25&radius_km=nan", "lat=1e400&lon=25",
                               "lat=54&lon=25&limit=0", "lat=54&lon=25&limit=201",
                               "lat=54&lon=25&only_priced=gal"])
def test_nearby_rejects_nan_inf_and_bad_values(client, q):
    r = client.get("/api/nearby?" + q)
    assert r.status_code == 422
    strict_json(r)


def test_nearby_far_away_empty(client, seeded):
    r = client.get("/api/nearby", params={"lat": 0, "lon": 0, "radius_km": 50})
    assert r.status_code == 200
    d = strict_json(r)
    assert d["stations"] == [] and d["count"] == 0 and d["priced"] == 0


# --------------------------------------------------------------------------
# /api/cheapest-lt papildomai
# --------------------------------------------------------------------------
def test_cheapest_max_age_boundary(client, conn):
    sid = add_station(conn, "node/20", "Riba", "Alytus", 54.4, 24.05)
    add_price(conn, sid, "D", 1.7, ago(days=3))  # lygiai 3 d. – įtraukiama
    sid2 = add_station(conn, "node/21", "Už ribos", "Alytus", 54.41, 24.06)
    add_price(conn, sid2, "D", 1.6, ago(days=3, seconds=1))
    r = strict_json(client.get("/api/cheapest-lt", params={"fuel": "D", "max_age_days": 3}))
    assert [s["id"] for s in r["stations"]] == [sid]
    r1 = strict_json(client.get("/api/cheapest-lt", params={"fuel": "D", "max_age_days": 1}))
    assert r1["stations"] == []


def test_cheapest_source_time_missing_uses_history_not_checked_at(client, conn):
    """CEO sprendimas V1: be updated_at_source šviežumas skaičiuojamas nuo
    paskutinio price_history įrašo (kada ši kaina atsirado), ne nuo checked_at,
    kuris atsinaujina kiekvieno sync metu ir rodytų „ką tik“."""
    sid = add_station(conn, "node/22", "Be šaltinio laiko", "Kaunas", 54.9, 23.9)
    add_price(conn, sid, "95", 1.65, updated=None, checked=iso(NOW))
    add_history(conn, sid, "95", 1.70, ago(days=5))
    add_history(conn, sid, "95", 1.65, ago(hours=2))
    r = strict_json(client.get("/api/cheapest-lt", params={"fuel": "95"}))
    assert [s["id"] for s in r["stations"]] == [sid]
    sp = r["stations"][0]["selected_price"]
    assert sp["freshness_text"] == "atnaujinta prieš 2 val." and sp["updated_at"] == ago(hours=2)

    # nei šaltinio laiko, nei istorijos: checked_at „dabar“ neturi padaryti kainos šviežios
    sid2 = add_station(conn, "node/23", "Nežinomas laikas", "Kaunas", 54.91, 23.91)
    add_price(conn, sid2, "95", 1.50, updated=None, checked=iso(NOW))
    r = strict_json(client.get("/api/cheapest-lt", params={"fuel": "95"}))
    assert [s["id"] for s in r["stations"]] == [sid]  # max_age_days=3 – nežinoma iškrenta
    r0 = strict_json(client.get("/api/cheapest-lt", params={"fuel": "95", "max_age_days": 0}))
    assert [s["id"] for s in r0["stations"]] == [sid2, sid]
    unk = r0["stations"][0]["selected_price"]
    assert unk["freshness"] == "stale" and unk["age_minutes"] is None
    assert unk["freshness_text"] == "atnaujinimo laikas nežinomas"
    # sort=updated: nežinomas laikas – po žinomų
    n = strict_json(client.get("/api/nearby", params={
        "lat": 54.9, "lon": 23.9, "fuel": "95", "sort": "updated"}))
    assert [s["id"] for s in n["stations"]] == [sid, sid2]


def test_cheapest_city_unknown_and_whitespace(client, seeded):
    r = strict_json(client.get("/api/cheapest-lt", params={"fuel": "D", "city": "Neringa"}))
    assert r["stations"] == [] and r["city"] == "Neringa"
    ws = strict_json(client.get("/api/cheapest-lt", params={"fuel": "D", "city": "   "}))
    assert ws["city"] is None and ws["count"] == 2  # C (8 d.) iškrenta


def test_cheapest_city_combined_with_age_and_ranks(client, seeded, conn):
    k = add_station(conn, "node/30", "Kaunas 1", "Kaunas", 54.9, 23.9)
    add_price(conn, k, "D", 1.5, ago(hours=1))
    r = strict_json(client.get("/api/cheapest-lt", params={
        "fuel": "D", "city": "vilnius", "max_age_days": 0}))
    assert [s["id"] for s in r["stations"]] == [seeded["C"], seeded["B"], seeded["A"]]
    assert [s["rank"] for s in r["stations"]] == [1, 2, 3]
    # vienoda kaina -> šviežesnė pirmiau (B 35 min., A 30 val.)


# --------------------------------------------------------------------------
# /api/station, history, batch papildomai
# --------------------------------------------------------------------------
def test_station_all_four_fuels(client, seeded):
    st = strict_json(client.get(f"/api/station/{seeded['A']}"))
    assert set(st["prices"]) == {"95", "98", "D", "LPG"}
    assert all(st["prices"][f] is not None for f in ("95", "98", "D", "LPG"))
    assert st["prices"]["98"]["freshness"] == "aging"
    assert "selected_price" not in st


def test_station_huge_id_rejected(client):
    assert client.get("/api/station/99999999999999999999").status_code == 422
    assert client.get("/api/station/-1").status_code == 422


def test_history_default_30_days_and_7(client, seeded):
    sid = seeded["A"]
    r = strict_json(client.get(f"/api/station/{sid}/history"))
    assert r["days"] == 30 and r["fuel"] == "D"
    # + galinis carried taškas ties now (S8)
    assert [p["price"] for p in r["points"]] == [2.049, 1.969, 1.999, 1.999]
    assert r["points"][-1] == {"t": iso(NOW), "price": 1.999, "carried": True}
    assert r["from"] == ago(days=30) and r["to"] == iso(NOW)
    r7 = strict_json(client.get(f"/api/station/{sid}/history", params={"days": 7}))
    assert [p["price"] for p in r7["points"]] == [2.049, 1.969, 1.999, 1.999]
    assert r7["points"][0]["carried"] is True and r7["points"][0]["t"] == ago(days=7)
    assert "carried" not in r7["points"][1]


def test_history_only_prior_point_is_flat_line(client, conn):
    """S8 (sąmoningai pakeista): vienintelis įrašas prieš 60 d. – kaina žinoma ilgiau
    nei 1 d., todėl grafikas turi prasmę (plokščia linija lango pradžia -> dabar):
    enough_data=True, nors realių pokyčių lange 0."""
    sid = add_station(conn, "node/40", "Sena", "Utena", 55.5, 25.6)
    add_history(conn, sid, "D", 1.8, ago(days=60))
    r = strict_json(client.get(f"/api/station/{sid}/history", params={"days": 7}))
    assert r["count"] == 2 and r["changes"] == 0 and r["enough_data"] is True
    assert all(p["carried"] for p in r["points"])
    assert [p["t"] for p in r["points"]] == [ago(days=7), iso(NOW)]
    assert r["message"] is None and r["min"] == r["max"] == 1.8


def test_history_fuel_isolated(client, seeded):
    r = strict_json(client.get(f"/api/station/{seeded['A']}/history", params={"fuel": "95"}))
    assert r["count"] == 0 and r["current"]["price"] == 1.749


def test_batch_whitespace_order_and_all_missing(client, seeded):
    r = strict_json(client.get("/api/stations/batch",
                               params={"ids": f" {seeded['C']} , {seeded['A']} "}))
    assert [s["id"] for s in r["stations"]] == [seeded["C"], seeded["A"]]
    assert "distance_km" not in r["stations"][0]
    none = strict_json(client.get("/api/stations/batch", params={"ids": "777,888"}))
    assert none["count"] == 0 and none["stations"] == [] and none["missing"] == [777, 888]


@pytest.mark.parametrize("ids,code", [
    ("99999999999999999999999", 400), ("1.5", 400), ("1;2", 400), ("x" * 601, 422),
])
def test_batch_more_validation(client, ids, code):
    r = client.get("/api/stations/batch", params={"ids": ids})
    assert r.status_code == code
    assert "detail" in strict_json(r)


def test_batch_51_duplicates_ok(client, seeded):
    # 51 reikšmė, bet unikalių 1 – leidžiama
    r = client.get("/api/stations/batch", params={"ids": ",".join([str(seeded["A"])] * 51)})
    assert r.status_code == 200 and strict_json(r)["count"] == 1


# --------------------------------------------------------------------------
# /api/geocode papildomai (be tinklo)
# --------------------------------------------------------------------------
def test_geocode_bad_payload_from_nominatim_is_404(client, monkeypatch):
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    for payload in ({"error": "x"}, [{"lat": "nan", "lon": "25"}],
                    [{"lat": "inf", "lon": "25"}], [{"lat": "abc"}], ["x"], None):
        monkeypatch.setattr(geo, "_fetch", lambda q, p=payload: p)
        r = client.get("/api/geocode", params={"q": "Kazkas " + str(id(payload))})
        assert r.status_code == 404, payload
        strict_json(r)


def test_geocode_cache_expired_refetches(client, conn, monkeypatch):
    conn.execute("INSERT INTO geocode_cache VALUES ('panevezys', 1.0, 1.0, 'senas', "
                 "'2020-01-01T00:00:00Z')")
    conn.commit()
    calls = []
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    monkeypatch.setattr(geo, "_fetch", lambda q: calls.append(q) or [
        {"lat": "55.73", "lon": "24.35", "display_name": "Panevėžys"}])
    r = strict_json(client.get("/api/geocode", params={"q": "Panevezys"}))
    assert calls == ["panevezys"] and r["cached"] is False and r["lat"] == 55.73
    again = strict_json(client.get("/api/geocode", params={"q": "panevezys"}))
    assert again["cached"] is True and calls == ["panevezys"]


def test_geocode_busy_returns_503(client, monkeypatch):
    def busy(q):
        raise geo.GeocodeBusy("perkrauta")

    monkeypatch.setattr(geo, "_throttled_fetch", busy)
    r = client.get("/api/geocode", params={"q": "Marijampolė"})
    assert r.status_code == 503 and strict_json(r)["detail"] == "perkrauta"


def test_geocode_fetch_params(monkeypatch):
    """Nominatim užklausa: countrycodes=lt, User-Agent, be pakartojimų."""
    seen = {}

    def fake_fetch_json(url, params=None, headers=None, timeout=None, retries=None, **kw):
        seen.update(url=url, params=params, headers=headers, retries=retries)
        return []

    monkeypatch.setattr(geo.http_util, "fetch_json", fake_fetch_json)
    geo._fetch("vilnius")
    assert seen["params"]["countrycodes"] == "lt"
    assert seen["headers"]["User-Agent"] and "python" not in seen["headers"]["User-Agent"].lower()
    assert seen["retries"] == 0 and "nominatim" in seen["url"]


# --------------------------------------------------------------------------
# Fallback: tuščia DB, sugedusi DB, planuoklio klaidos
# --------------------------------------------------------------------------
def test_empty_db_all_endpoints_ok(client):
    checks = [
        ("/api/nearby", {"lat": 54.9, "lon": 23.9}),
        ("/api/nearby", {"lat": 54.9, "lon": 23.9, "sort": "updated"}),
        ("/api/nearby", {"lat": 54.9, "lon": 23.9, "sort": "distance"}),
        ("/api/cheapest-lt", {"fuel": "95", "city": "Kaunas"}),
        ("/api/cheapest-lt", {"max_age_days": 0}),
        ("/api/cities", {}),
        ("/api/status", {}),
        ("/api/stations/batch", {"ids": "1,2"}),
    ]
    for path, params in checks:
        r = client.get(path, params=params)
        assert r.status_code == 200, (path, r.text)
        strict_json(r)
    assert strict_json(client.get("/api/cities")) == {"count": 0, "cities": []}
    st = strict_json(client.get("/api/status"))
    assert st["prices"] == 0 and st["last_attempt"] is None
    assert st["prices_by_fuel"] == {"95": 0, "98": 0, "D": 0, "LPG": 0}
    assert client.get("/api/station/1").status_code == 404
    assert client.get("/api/station/1/history").status_code == 404


def test_db_unavailable_returns_503_json(tmp_path, monkeypatch):
    # KURO_DB_PATH rodo į katalogą – sqlite negali atidaryti -> 503, ne 500
    bad = tmp_path / "katalogas"
    bad.mkdir()
    monkeypatch.setenv("KURO_DB_PATH", str(bad))
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    with TestClient(main.create_app()) as c:
        for path in ("/api/status", "/api/cities", "/api/station/1",
                     "/api/nearby?lat=54.9&lon=23.9"):
            r = c.get(path)
            assert r.status_code == 503, path
            assert strict_json(r) == {"detail": "Duomenų bazė laikinai nepasiekiama."}


def test_scheduler_start_failure_does_not_break_api(db_path, monkeypatch):
    monkeypatch.setenv("DISABLE_SCHEDULER", "0")

    def broken(runner):
        raise RuntimeError("apscheduler sugedo")

    monkeypatch.setattr(main, "_start_scheduler", broken)
    with TestClient(main.create_app()) as c:
        assert c.app.state.scheduler is None
        r = c.get("/api/status")
        assert r.status_code == 200 and strict_json(r)["scheduler"]["enabled"] is False


def test_scheduler_job_error_is_swallowed(db_path, monkeypatch, conn):
    """Planuoklio darbas su sync_all klaida neužlaužia nei planuoklio, nei API."""
    monkeypatch.setenv("DISABLE_SCHEDULER", "0")
    calls = []

    def broken(c):
        calls.append(1)
        raise ConnectionError("Overpass nepasiekiamas")

    monkeypatch.setattr(run_all, "sync_all", broken)
    with TestClient(main.create_app()) as c:
        sched = c.app.state.scheduler
        job = sched.get_job("sync_all")
        assert job.func(**job.kwargs) is True  # tas pats kvietimas, kurį daro planuoklis
        assert calls == [1]
        runner = c.app.state.runner
        assert runner.last_error == "Overpass nepasiekiamas" and runner.running is False
        assert sched.running and sched.get_job("sync_all") is not None
        r = c.get("/api/status")
        assert r.status_code == 200 and strict_json(r)["scheduler"]["running"] is False
        assert c.get("/api/cheapest-lt").status_code == 200


def test_scheduler_recent_sync_delays_first_run(db_path, monkeypatch, conn):
    monkeypatch.setenv("DISABLE_SCHEDULER", "0")
    monkeypatch.setattr(run_all, "sync_all", lambda c: {"osm": None, "prices": {}})
    add_station(conn, "node/50", "X", "Vilnius", 54.7, 25.3)
    now = db.utcnow_iso()
    db.log_sync(conn, "ena", "LT", now, "ok", 1, 1)
    with TestClient(main.create_app()) as c:
        job = c.app.state.scheduler.get_job("sync_all")
        delta = (job.next_run_time - datetime.now(timezone.utc)).total_seconds()
        assert 2 * 3600 - 60 < delta <= 2 * 3600
        nr = strict_json(c.get("/api/status"))["scheduler"]["next_run"]
        assert nr is not None and nr.endswith("Z")


def test_scheduler_bad_interval_env_falls_back(db_path, monkeypatch):
    monkeypatch.setenv("DISABLE_SCHEDULER", "0")
    monkeypatch.setenv("KURO_SYNC_INTERVAL_H", "abc")
    monkeypatch.setattr(run_all, "sync_all", lambda c: {"osm": None, "prices": {}})
    with TestClient(main.create_app()) as c:
        job = c.app.state.scheduler.get_job("sync_all")
        assert job.trigger.interval == timedelta(hours=2)


def test_sync_runner_rejects_concurrent_run(monkeypatch, db_path):
    started, release = threading.Event(), threading.Event()

    def slow(c):
        started.set()
        release.wait(5)
        return {"osm": None, "prices": {}}

    monkeypatch.setattr(run_all, "sync_all", slow)
    runner = main.SyncRunner()
    t = runner.start_background("a")
    assert started.wait(5)
    assert runner.running is True and runner.run("b") is False
    release.set()
    t.join(5)
    assert runner.running is False and runner.last_error is None


def test_refresh_409_while_running(client, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(c):
        started.set()
        release.wait(5)
        return {"osm": None, "prices": {}}

    monkeypatch.setattr(run_all, "sync_all", slow)
    assert client.post("/api/refresh").status_code == 202
    assert started.wait(5)
    r = client.post("/api/refresh")
    assert r.status_code == 409 and strict_json(r)["detail"] == "Atnaujinimas jau vyksta."
    assert strict_json(client.get("/api/status"))["scheduler"]["running"] is True
    release.set()


# --------------------------------------------------------------------------
# NaN / Infinity: visi endpoint'ai grąžina griežtai validų JSON
# --------------------------------------------------------------------------
def test_all_endpoints_strict_json(client, seeded, conn, monkeypatch):
    db.log_sync(conn, "ena", "LT", ago(hours=1), "ok", 4, 6)
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    monkeypatch.setattr(geo, "_fetch", lambda q: [
        {"lat": "54.6872", "lon": "25.2797", "display_name": "Vilnius"}])
    a = seeded["A"]
    urls = [
        f"/api/nearby?lat={VILNIUS[0]}&lon={VILNIUS[1]}&sort={s}&fuel={f}"
        for s in ("price", "distance", "updated") for f in ("95", "98", "D", "LPG")
    ] + [
        "/api/cheapest-lt?fuel=D", "/api/cheapest-lt?fuel=D&city=Vilnius&max_age_days=0",
        "/api/cities", "/api/status", f"/api/station/{a}",
        f"/api/station/{a}/history?fuel=D&days=7", f"/api/station/{a}/history?fuel=D&days=30",
        f"/api/station/{a}/history?fuel=LPG", f"/api/stations/batch?ids={a},{seeded['D']},999",
        "/api/geocode?q=Vilnius", "/api/station/99999", "/api/nera",
        "/api/nearby?lat=nan&lon=1",
    ]
    for u in urls:
        r = client.get(u)
        assert r.headers["content-type"].startswith("application/json"), u
        body = strict_json(r)  # meta ValueError ant NaN/Infinity
        assert "NaN" not in r.text and "Infinity" not in r.text, u
        assert body is not None
    assert strict_json(client.post("/api/refresh")) is not None


def test_strict_json_helper_detects_nan():
    class R:
        content = b'{"x": NaN}'

    with pytest.raises(ValueError):
        strict_json(R())


# --------------------------------------------------------------------------
# Pataisyta: Infinity DB'je (apeinant upsert_price) -> anksčiau 500 ne-JSON atsakymas.
# Dabar price_object filtruoja ne-baigtines reikšmes (kaina -> null, prev -> null).
# --------------------------------------------------------------------------
def test_infinite_price_in_db_does_not_500(db_path, conn):
    sid = add_station(conn, "node/60", "Inf", "Vilnius", 54.0, 25.0)
    add_price(conn, sid, "D", 1.5, ago(hours=1), prev=float("inf"))
    add_price(conn, sid, "95", float("inf"), ago(hours=1))
    with TestClient(main.create_app(), raise_server_exceptions=False) as c:
        r = c.get(f"/api/station/{sid}")
        assert r.status_code == 200
        st = strict_json(r)
        assert st["prices"]["D"]["prev_price"] is None and st["prices"]["D"]["price"] == 1.5
        assert st["prices"]["95"] is None
        ch = c.get("/api/cheapest-lt", params={"fuel": "95"})
        assert ch.status_code == 200 and strict_json(ch)["stations"] == []


def test_unexpected_error_is_json_500_with_cors(db_path, monkeypatch):
    """S1: bet kokia nenumatyta klaida -> JSON 500 su CORS ir saugumo antraštėmis."""
    def boom(*a, **kw):
        raise RuntimeError("netikėta")

    monkeypatch.setattr(main, "_prices_for", boom)
    with TestClient(main.create_app(), raise_server_exceptions=False) as c:
        r = c.get("/api/stations/batch", params={"ids": "1"},
                  headers={"Origin": "capacitor://localhost"})
        assert r.status_code == 500
        assert strict_json(r) == {"detail": "Vidinė serverio klaida."}
        assert r.headers["access-control-allow-origin"] == "capacitor://localhost"
        assert r.headers["x-content-type-options"] == "nosniff"


# --------------------------------------------------------------------------
# CORS / metodai
# --------------------------------------------------------------------------
@pytest.mark.parametrize("origin", ["capacitor://localhost", "http://localhost",
                                    "https://localhost"])
def test_cors_preflight_origins(client, origin):
    r = client.options("/api/stations/batch", headers={
        "Origin": origin, "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin
    assert "access-control-allow-credentials" not in r.headers


def test_cors_preflight_not_rate_limited(db_path, monkeypatch):
    monkeypatch.setenv("KURO_RATE_LIMIT", "1")
    with TestClient(main.create_app()) as c:
        for _ in range(5):
            r = c.options("/api/status", headers={
                "Origin": "capacitor://localhost", "Access-Control-Request-Method": "GET"})
            assert r.status_code == 200


def test_wrong_method_on_get_endpoint(client):
    r = client.request("PUT", "/api/status")
    assert r.status_code == 405 and strict_json(r)["detail"] == "Metodas neleidžiamas."
    # catch-all /api/{rest} tik GET -> POST į GET endpoint'ą = 405
    r = client.post("/api/status")
    assert r.status_code == 405 and strict_json(r)["detail"] == "Metodas neleidžiamas."
    assert client.get("/api/nera").status_code == 404
