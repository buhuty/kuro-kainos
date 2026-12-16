"""FastAPI API testai (be tinklo; Nominatim mock'inamas)."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import database as db
from backend import freshness
from backend import geocode as geo
from backend import main
from backend.scrapers import http_util, run_all

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
VILNIUS = (54.6872, 25.2797)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(**kw) -> str:
    return iso(NOW - timedelta(**kw))


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setenv("KURO_DB_PATH", path)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("KURO_ADMIN_TOKEN", raising=False)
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
    app = main.create_app()
    # loopback klientas: POST /api/refresh be tokeno leidžiamas tik iš 127.0.0.1 / ::1
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c


def add_station(conn, key, name, brand, city, lat, lon, address="Testo g. 1"):
    sid = db.upsert_station(conn, key, name, brand, address, city, lat, lon)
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
    """Vilniuje 3 degalinės (A arti/brangi, B toliau/pigi, C be D kainos), Šiauliuose 1, Kaune 1."""
    ids = {}
    ids["A"] = add_station(conn, "node/1", "Neste Centras", "Neste", "Vilnius", 54.6880, 25.2800)
    ids["B"] = add_station(conn, "node/2", "Viada Žirmūnai", "Viada", "Vilnius", 54.7100, 25.3000)
    ids["C"] = add_station(conn, "node/3", "Circle K LPG", "Circle K", "Vilnius", 54.6900, 25.2700)
    ids["S"] = add_station(conn, "node/4", "Orlen Šiauliai", "Orlen", "Šiauliai", 55.9333, 23.3167)
    ids["K"] = add_station(conn, "node/5", "EMSI Kaunas", "EMSI", "Kaunas", 54.8985, 23.9036)
    add_price(conn, ids["A"], "D", 2.099, ago(minutes=10), prev=2.119)
    add_price(conn, ids["A"], "95", 1.699, ago(hours=30))
    add_price(conn, ids["B"], "D", 1.999, ago(hours=5))
    add_price(conn, ids["C"], "LPG", 0.799, ago(days=2))
    add_price(conn, ids["S"], "D", 1.949, ago(days=1))
    add_price(conn, ids["K"], "D", 1.899, ago(days=8))  # sena – iškrenta su max_age_days=3
    return ids


# --------------------------------------------------------------------------
# Šviežumas (funkcijos su now parametru)
# --------------------------------------------------------------------------
@pytest.mark.parametrize("delta,status", [
    (timedelta(0), "fresh"),
    (timedelta(hours=23, minutes=59), "fresh"),
    (timedelta(hours=23, minutes=59, seconds=59), "fresh"),
    (timedelta(hours=24), "aging"),
    (timedelta(hours=48), "aging"),
    (timedelta(hours=72), "aging"),
    (timedelta(hours=72, seconds=1), "stale"),
    (timedelta(days=8), "stale"),
])
def test_freshness_thresholds(delta, status):
    assert freshness.describe(iso(NOW - delta), now=NOW)["freshness"] == status


@pytest.mark.parametrize("delta,text", [
    (timedelta(seconds=30), "atnaujinta ką tik"),
    (timedelta(minutes=1), "atnaujinta prieš 1 min."),
    (timedelta(minutes=35), "atnaujinta prieš 35 min."),
    (timedelta(hours=5, minutes=20), "atnaujinta prieš 5 val."),
    (timedelta(hours=23, minutes=59), "atnaujinta prieš 23 val."),
    (timedelta(days=2, hours=3), "atnaujinta prieš 2 d."),
    (timedelta(days=8), "atnaujinta prieš 8 d."),
])
def test_freshness_text(delta, text):
    assert freshness.describe(iso(NOW - delta), now=NOW)["freshness_text"] == text


def test_freshness_future_and_unknown():
    d = freshness.describe(iso(NOW + timedelta(minutes=5)), now=NOW)
    assert d["age_minutes"] == 0 and d["freshness"] == "fresh"
    u = freshness.describe(None, now=NOW)
    assert u["age_minutes"] is None and u["freshness"] == "stale"
    assert freshness.describe("blogas", now=NOW)["age_minutes"] is None


def test_price_object_diff_and_fallback_time():
    """Be šaltinio laiko: naudojamas paskutinis istorijos įrašas, NE checked_at."""
    row = {"fuel": "D", "price": 2.099, "prev_price": 2.119, "updated_at_source": None,
           "checked_at": iso(NOW), "last_change_at": ago(minutes=35), "source": "ena"}
    obj = freshness.price_object(row, NOW)
    assert obj["price_diff"] == -0.02
    assert obj["updated_at"] == row["last_change_at"]
    assert obj["freshness_text"] == "atnaujinta prieš 35 min."
    row2 = dict(row, prev_price=None)
    assert freshness.price_object(row2, NOW)["price_diff"] is None
    # nei šaltinio laiko, nei istorijos -> nežinoma (ne „ką tik“ iš checked_at)
    unk = freshness.price_object(dict(row, last_change_at=None), NOW)
    assert unk["updated_at"] is None and unk["age_minutes"] is None
    assert unk["freshness"] == "stale"
    assert unk["freshness_text"] == "atnaujinimo laikas nežinomas"


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), 0, -1.5,
                                 "abc", None, True])
def test_price_object_rejects_bad_price(bad):
    row = {"fuel": "D", "price": bad, "prev_price": None, "updated_at_source": ago(hours=1),
           "checked_at": iso(NOW), "source": "ena"}
    assert freshness.price_object(row, NOW) is None
    ok = freshness.price_object(dict(row, price=1.5, prev_price=bad), NOW)
    assert ok["price"] == 1.5 and ok["prev_price"] is None and ok["price_diff"] is None


def test_fold():
    assert main.fold("Šiauliai") == main.fold("siauliai") == main.fold(" SIAULIAI ") == "siauliai"
    assert main.fold("Panevėžys") == "panevezys"
    assert main.fold("Kėdainiai") == main.fold("KEDAINIAI")


# --------------------------------------------------------------------------
# /api/nearby
# --------------------------------------------------------------------------
def test_nearby_sort_price(client, seeded):
    r = client.get("/api/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                          "radius_km": 5, "fuel": "D"})
    assert r.status_code == 200
    data = r.json()
    ids = [s["id"] for s in data["stations"]]
    # B pigiausia, A brangesnė, C be D kainos – gale.
    assert ids == [seeded["B"], seeded["A"], seeded["C"]]
    assert data["priced"] == 2 and data["total"] == 3
    st = data["stations"][1]
    assert set(st) >= {"id", "name", "brand", "address", "city", "lat", "lon",
                       "distance_km", "prices", "source", "selected_price"}
    assert set(st["prices"]) == {"95", "98", "D", "LPG"}
    assert st["prices"]["98"] is None
    sp = st["selected_price"]
    assert sp["price"] == 2.099 and sp["prev_price"] == 2.119 and sp["price_diff"] == -0.02
    assert sp["freshness"] == "fresh" and sp["freshness_text"] == "atnaujinta prieš 10 min."
    assert sp["age_minutes"] == 10
    assert st["prices"]["95"]["freshness"] == "aging"
    assert data["stations"][2]["selected_price"] is None
    assert st["distance_km"] < 0.1


def test_nearby_sort_distance_and_updated(client, seeded):
    base = {"lat": VILNIUS[0], "lon": VILNIUS[1], "radius_km": 5, "fuel": "D"}
    d = client.get("/api/nearby", params={**base, "sort": "distance"}).json()
    dist = [s["distance_km"] for s in d["stations"]]
    assert dist == sorted(dist) and d["stations"][0]["id"] == seeded["A"]
    u = client.get("/api/nearby", params={**base, "sort": "updated"}).json()
    assert [s["id"] for s in u["stations"]] == [seeded["A"], seeded["B"], seeded["C"]]


def test_nearby_only_priced_and_radius(client, seeded):
    base = {"lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "D"}
    r = client.get("/api/nearby", params={**base, "only_priced": "true"}).json()
    assert all(s["selected_price"] for s in r["stations"]) and r["count"] == 2
    small = client.get("/api/nearby", params={**base, "radius_km": 0.5}).json()
    assert [s["id"] for s in small["stations"]] == [seeded["A"]]
    big = client.get("/api/nearby", params={**base, "radius_km": 50}).json()
    assert seeded["K"] not in [s["id"] for s in big["stations"]]  # Kaunas ~90 km


def test_nearby_98_has_no_data(client, seeded):
    r = client.get("/api/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1], "fuel": "98"})
    assert r.status_code == 200
    assert r.json()["priced"] == 0
    assert all(s["selected_price"] is None for s in r.json()["stations"])


@pytest.mark.parametrize("params", [
    {"lat": 91, "lon": 25},
    {"lat": 54, "lon": 181},
    {"lat": "abc", "lon": 25},
    {"lon": 25},
    {"lat": 54, "lon": 25, "radius_km": 0.1},
    {"lat": 54, "lon": 25, "radius_km": 51},
    {"lat": 54, "lon": 25, "fuel": "E85"},
    {"lat": 54, "lon": 25, "sort": "name"},
])
def test_nearby_validation(client, params):
    r = client.get("/api/nearby", params=params)
    assert r.status_code == 422
    assert r.json()["detail"].startswith("Netinkami užklausos parametrai")


# --------------------------------------------------------------------------
# /api/cheapest-lt ir /api/cities
# --------------------------------------------------------------------------
def test_cheapest_default_max_age(client, seeded):
    r = client.get("/api/cheapest-lt", params={"fuel": "D"})
    assert r.status_code == 200
    ids = [s["id"] for s in r.json()["stations"]]
    # Kaunas (1,899, 8 d.) iškrenta dėl max_age_days=3
    assert ids == [seeded["S"], seeded["B"], seeded["A"]]
    assert r.json()["stations"][0]["rank"] == 1
    assert r.json()["stations"][0]["selected_price"]["freshness"] == "aging"


def test_cheapest_no_age_limit_and_limit(client, seeded):
    r = client.get("/api/cheapest-lt", params={"fuel": "D", "max_age_days": 0}).json()
    assert r["stations"][0]["id"] == seeded["K"]
    old = r["stations"][0]["selected_price"]
    assert old["freshness"] == "stale" and old["freshness_text"] == "atnaujinta prieš 8 d."
    one = client.get("/api/cheapest-lt", params={"fuel": "D", "limit": 1}).json()
    assert one["count"] == 1


@pytest.mark.parametrize("city", ["Siauliai", "šiauliai", "ŠIAULIAI", " siauliai "])
def test_cheapest_city_diacritics(client, seeded, city):
    r = client.get("/api/cheapest-lt", params={"fuel": "D", "city": city}).json()
    assert [s["id"] for s in r["stations"]] == [seeded["S"]]


def test_cheapest_empty_city_means_all(client, seeded):
    r = client.get("/api/cheapest-lt", params={"fuel": "D", "city": ""}).json()
    assert r["count"] == 3 and r["city"] is None


def test_cheapest_98_empty(client, seeded):
    r = client.get("/api/cheapest-lt", params={"fuel": "98"})
    assert r.status_code == 200 and r.json()["stations"] == []


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 51}, {"fuel": "X"}, {"max_age_days": -1}, {"city": "x" * 61},
])
def test_cheapest_validation(client, params):
    assert client.get("/api/cheapest-lt", params=params).status_code == 422


def test_cities(client, seeded, conn):
    add_station(conn, "node/6", "Neste", "Neste", "VILNIUS", 54.7, 25.25)  # kita rašyba
    r = client.get("/api/cities").json()
    by = {c["city"]: c["count"] for c in r["cities"]}
    assert by["Vilnius"] == 4 and by["Šiauliai"] == 1 and "VILNIUS" not in by
    assert r["cities"][0]["city"] == "Vilnius"


# --------------------------------------------------------------------------
# /api/station, history, batch
# --------------------------------------------------------------------------
def test_station_detail_and_404(client, seeded):
    r = client.get(f"/api/station/{seeded['A']}")
    assert r.status_code == 200
    st = r.json()
    assert st["name"] == "Neste Centras" and st["prices"]["D"]["price"] == 2.099
    assert st["prices"]["LPG"] is None and "distance_km" not in st
    nf = client.get("/api/station/99999")
    assert nf.status_code == 404 and nf.json() == {"detail": "Degalinė nerasta."}
    assert client.get("/api/station/abc").status_code == 422
    assert client.get("/api/station/0").status_code == 422


def test_history(client, seeded, conn):
    sid = seeded["A"]
    add_history(conn, sid, "D", 2.159, ago(days=40))  # prieš langą -> carried
    add_history(conn, sid, "D", 2.119, ago(days=20))
    add_history(conn, sid, "D", 2.099, ago(minutes=10))
    add_history(conn, sid, "95", 1.699, ago(days=1))
    r = client.get(f"/api/station/{sid}/history", params={"fuel": "D", "days": 30}).json()
    # 2 realūs + carried pradžia + carried galas ties now
    assert r["count"] == 4 and r["changes"] == 2 and r["enough_data"] is True
    assert r["points"][0] == {"t": ago(days=30), "price": 2.159, "carried": True}
    assert r["points"][-1] == {"t": iso(NOW), "price": 2.099, "carried": True}
    assert [p["price"] for p in r["points"]] == [2.159, 2.119, 2.099, 2.099]
    assert r["min"] == 2.099 and r["max"] == 2.159
    assert r["current"]["price"] == 2.099
    r7 = client.get(f"/api/station/{sid}/history", params={"fuel": "D", "days": 7}).json()
    assert [p["price"] for p in r7["points"]] == [2.119, 2.099, 2.099]
    assert r7["points"][0]["carried"] is True and r7["changes"] == 1
    assert r7["enough_data"] is True  # kaina žinoma ilgiau nei 1 d.


def test_history_single_recent_point_not_enough(client, seeded, conn):
    sid = seeded["B"]
    add_history(conn, sid, "D", 1.999, ago(hours=5))
    r = client.get(f"/api/station/{sid}/history", params={"fuel": "D", "days": 7}).json()
    assert r["changes"] == 1 and r["count"] == 2  # + galinis carried
    assert r["enough_data"] is False and r["message"] == "Kaupiama istorija"


def test_history_empty_and_errors(client, seeded):
    r = client.get(f"/api/station/{seeded['B']}/history", params={"fuel": "LPG"}).json()
    assert r["count"] == 0 and r["min"] is None and r["max"] is None
    assert r["enough_data"] is False and r["message"] == "Kaupiama istorija"
    assert r["current"] is None
    assert client.get("/api/station/99999/history").status_code == 404
    assert client.get(f"/api/station/{seeded['B']}/history?days=0").status_code == 422
    assert client.get(f"/api/station/{seeded['B']}/history?days=91").status_code == 422
    assert client.get(f"/api/station/{seeded['B']}/history?fuel=X").status_code == 422


def test_batch(client, seeded):
    ids = f"{seeded['K']},{seeded['A']},9999,{seeded['A']}"
    r = client.get("/api/stations/batch", params={"ids": ids}).json()
    assert [s["id"] for s in r["stations"]] == [seeded["K"], seeded["A"]]
    assert r["missing"] == [9999] and r["count"] == 2
    assert r["stations"][1]["prices"]["D"]["price"] == 2.099


@pytest.mark.parametrize("ids,code", [
    ("1,a", 400), (",,", 400), ("0", 400), ("-5", 400),
    (",".join(str(i) for i in range(1, 52)), 400), ("", 422),
])
def test_batch_validation(client, ids, code):
    r = client.get("/api/stations/batch", params={"ids": ids})
    assert r.status_code == code
    assert "detail" in r.json()


def test_batch_max_50_ok(client, seeded):
    ids = ",".join(str(i) for i in range(1, 51))
    assert client.get("/api/stations/batch", params={"ids": ids}).status_code == 200


# --------------------------------------------------------------------------
# /api/geocode
# --------------------------------------------------------------------------
@pytest.fixture
def fake_nominatim(monkeypatch):
    calls = []

    def fetch(q):
        calls.append(q)
        return [{"lat": "54.6870", "lon": "25.2800", "display_name": "Vilnius, Lietuva"}]

    monkeypatch.setattr(geo, "_fetch", fetch)
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    monkeypatch.setattr(geo, "_last_call", 0.0)
    return calls


def test_geocode_and_cache(client, fake_nominatim):
    r = client.get("/api/geocode", params={"q": "Vilnius"})
    assert r.status_code == 200
    assert r.json() == {"query": "vilnius", "lat": 54.687, "lon": 25.28,
                        "display_name": "Vilnius, Lietuva", "cached": False}
    r2 = client.get("/api/geocode", params={"q": "  VILNIUS "})
    assert r2.status_code == 200 and r2.json()["cached"] is True
    assert fake_nominatim == ["vilnius"]  # antras kvietimas neina į tinklą


def test_geocode_not_found(client, monkeypatch):
    monkeypatch.setattr(geo, "_fetch", lambda q: [])
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    r = client.get("/api/geocode", params={"q": "Neegzistuojantis kaimas"})
    assert r.status_code == 404 and "nerastas" in r.json()["detail"]


@pytest.mark.parametrize("err,code", [
    (http_util.HttpError("ConnectTimeout", None), 503),
    (http_util.HttpError("HTTP 503", 503), 503),
    (http_util.HttpError("HTTP 403", 403), 502),
])
def test_geocode_network_error(client, monkeypatch, err, code):
    def boom(q):
        raise err

    monkeypatch.setattr(geo, "_fetch", boom)
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    r = client.get("/api/geocode", params={"q": "Kaunas"})
    assert r.status_code == code
    assert "Nominatim" in r.json()["detail"] and "GPS" in r.json()["detail"]


def test_geocode_stale_cache_fallback(client, conn, monkeypatch):
    conn.execute("INSERT INTO geocode_cache VALUES ('kaunas', 54.9, 23.9, 'Kaunas', "
                 "'2020-01-01T00:00:00Z')")
    conn.commit()

    def boom(q):
        raise http_util.HttpError("ConnectError", None)

    monkeypatch.setattr(geo, "_fetch", boom)
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    r = client.get("/api/geocode", params={"q": "Kaunas"})
    assert r.status_code == 200 and r.json()["cached"] is True and r.json()["lat"] == 54.9


@pytest.mark.parametrize("q,code", [("a", 422), ("x" * 121, 422), ("   ", 400)])
def test_geocode_validation(client, fake_nominatim, q, code):
    assert client.get("/api/geocode", params={"q": q}).status_code == code
    assert fake_nominatim == []


def test_geocode_throttle_one_per_second(monkeypatch, conn):
    """Du skirtingi kvietimai iš eilės – antras palaukia ~1 s."""
    sleeps = []
    clock = [100.0]
    monkeypatch.setattr(geo, "_fetch", lambda q: [{"lat": "55", "lon": "24"}])
    monkeypatch.setattr(geo, "_sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(geo, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(geo, "_last_call", 0.0)
    geo.geocode(conn, "Alytus")
    clock[0] += 0.3
    geo.geocode(conn, "Utena")
    assert len(sleeps) == 1 and sleeps[0] == pytest.approx(0.7)


# --------------------------------------------------------------------------
# /api/status, /api/refresh, planuoklis
# --------------------------------------------------------------------------
def test_status(client, seeded, conn):
    db.log_sync(conn, "osm", "LT", ago(days=1), "ok", 5, 0)
    db.log_sync(conn, "ena", "LT", ago(hours=1), "ok", 5, 6)
    db.log_sync(conn, "ena", "LT", ago(minutes=5), "error", message="timeout")
    r = client.get("/api/status").json()
    assert r["stations"] == 5 and r["prices"] == 6 and r["stations_with_prices"] == 5
    assert r["prices_by_fuel"] == {"95": 1, "98": 0, "D": 4, "LPG": 1}
    assert r["last_sync"]["at"] is not None  # sėkmingas ena, ne paskutinis error
    assert r["last_attempt"]["status"] == "error"
    assert set(r["last_success_by_job"]) == {"osm", "ena"}
    assert r["sources"]["prices"] == ["ena"]
    assert r["scheduler"]["enabled"] is False


def test_status_empty_db(client):
    r = client.get("/api/status").json()
    assert r["stations"] == 0 and r["last_sync"]["at"] is None
    assert r["last_sync"]["freshness_text"] == "dar nesinchronizuota"


def test_scheduler_disabled(client):
    assert client.app.state.scheduler is None


def test_scheduler_enabled_registers_job(db_path, monkeypatch):
    monkeypatch.setenv("DISABLE_SCHEDULER", "0")
    monkeypatch.setattr(run_all, "sync_all", lambda conn: {"osm": None, "prices": {}})
    app = main.create_app()
    with TestClient(app) as c:
        sched = c.app.state.scheduler
        assert sched is not None and sched.running
        job = sched.get_job("sync_all")
        assert job.max_instances == 1 and job.coalesce is True
        assert job.trigger.interval == timedelta(hours=2)
        # DB tuščia -> pirmas paleidimas po ~30 s
        delta = (job.next_run_time - datetime.now(timezone.utc)).total_seconds()
        assert 0 < delta <= 31
        assert c.get("/api/status").json()["scheduler"]["enabled"] is True
    assert app.state.scheduler is None


def test_refresh_runs_in_background_and_cooldown(client, monkeypatch):
    done = threading.Event()

    def fake_sync(conn):
        done.set()
        return {"osm": "skipped", "prices": {"ena": {"status": "ok"}}}

    monkeypatch.setattr(run_all, "sync_all", fake_sync)
    r = client.post("/api/refresh")
    assert r.status_code == 202 and r.json()["status"] == "started"
    assert done.wait(5)
    r2 = client.post("/api/refresh")
    assert r2.status_code in (409, 429)
    for _ in range(50):
        if not client.app.state.runner.running:
            break
        threading.Event().wait(0.05)
    r3 = client.post("/api/refresh")
    assert r3.status_code == 429 and "10 min" in r3.json()["detail"]
    assert "Retry-After" in r3.headers
    assert client.get("/api/refresh").status_code in (404, 405)  # tik POST


def test_refresh_scheduler_error_only_logged(client, monkeypatch):
    def broken(conn):
        raise RuntimeError("sugedo")

    monkeypatch.setattr(run_all, "sync_all", broken)
    runner = client.app.state.runner
    assert runner.run("test") is True
    assert runner.last_error == "sugedo" and runner.running is False


def test_refresh_admin_token(db_path, monkeypatch):
    monkeypatch.setenv("KURO_ADMIN_TOKEN", "slaptas")
    monkeypatch.setattr(run_all, "sync_all", lambda conn: {"osm": None, "prices": {}})
    with TestClient(main.create_app()) as c:
        assert c.post("/api/refresh").status_code == 403
        assert c.post("/api/refresh", headers={"X-Admin-Token": "blogas"}).status_code == 403
        assert c.post("/api/refresh", headers={"X-Admin-Token": "slaptas"}).status_code == 202


# --------------------------------------------------------------------------
# Rate limit, CORS, antraštės, statika, klaidos
# --------------------------------------------------------------------------
def test_rate_limit_api(db_path, monkeypatch):
    monkeypatch.setenv("KURO_RATE_LIMIT", "5")
    with TestClient(main.create_app()) as c:
        codes = [c.get("/api/status").status_code for _ in range(7)]
        assert codes == [200] * 5 + [429, 429]
        r = c.get("/api/cities")
        assert r.status_code == 429
        assert r.json()["detail"] == "Per daug užklausų. Bandykite vėliau."
        assert int(r.headers["Retry-After"]) >= 1


def test_rate_limit_geocode(db_path, monkeypatch, fake_nominatim):
    monkeypatch.setenv("KURO_GEOCODE_RATE_LIMIT", "3")
    with TestClient(main.create_app()) as c:
        codes = [c.get("/api/geocode", params={"q": "Vilnius"}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        assert c.get("/api/status").status_code == 200  # kiti API neblokuojami


def test_rate_limiter_unit():
    rl = main.RateLimiter(2, window_s=60, max_keys=3)
    assert rl.hit("a") is None and rl.hit("a") is None and rl.hit("a") is not None
    for k in "bcdefg":  # neauga be ribų
        rl.hit(k)
    assert len(rl._hits) <= 3


def test_rate_limiter_lru_keeps_active_keys():
    """V2: perpildžius išmetamas seniausiai naudotas raktas, ne visa lentelė."""
    rl = main.RateLimiter(2, window_s=60, max_keys=3)
    rl.hit("a"), rl.hit("a")           # 'a' išnaudojo limitą
    rl.hit("b"), rl.hit("c")
    assert rl.hit("a") is not None      # 'a' tampa naujausiu
    rl.hit("d")                         # išmetamas 'b' (seniausias), ne 'a'
    assert list(rl._hits) == ["c", "a", "d"]
    assert rl.hit("a") is not None      # 'a' limitas neatstatytas


def test_client_key_ipv6_grouped_by_64():
    a = main.client_key("2001:db8:1:2:aaaa::1")
    b = main.client_key("2001:db8:1:2:ffff:1:2:3")
    assert a == b == "2001:db8:1:2::/64"
    assert main.client_key("2001:db8:1:3::1") != a
    assert main.client_key("192.168.1.5") == "192.168.1.5"
    assert main.client_key("::ffff:10.0.0.1") == "10.0.0.1"
    assert main.client_key(None) == "unknown" and main.client_key("testclient") == "testclient"


def test_rate_limit_ipv6_rotation_blocked(db_path, monkeypatch):
    monkeypatch.setenv("KURO_RATE_LIMIT", "2")
    app = main.create_app()
    codes = []
    for host in ("2001:db8::1", "2001:db8::2", "2001:db8::3"):  # tas pats /64
        with TestClient(app, client=(host, 1)) as c:
            codes.append(c.get("/api/cities").status_code)
    assert codes == [200, 200, 429]


@pytest.mark.parametrize("host,ok", [("127.0.0.1", True), ("::1", True), ("127.0.0.5", True),
                                     ("192.168.1.10", False), ("testclient", False)])
def test_is_loopback(host, ok):
    assert main.is_loopback(host) is ok


def test_refresh_non_loopback_forbidden_without_token(db_path, monkeypatch):
    """V4: be KURO_ADMIN_TOKEN rankinis atnaujinimas tik iš loopback."""
    monkeypatch.setattr(run_all, "sync_all", lambda conn: {"osm": None, "prices": {}})
    with TestClient(main.create_app(), client=("192.168.1.20", 4000)) as c:
        r = c.post("/api/refresh")
        assert r.status_code == 403 and "KURO_ADMIN_TOKEN" in r.json()["detail"]
    monkeypatch.setenv("KURO_ADMIN_TOKEN", "slaptas")
    with TestClient(main.create_app(), client=("192.168.1.20", 4000)) as c:
        assert c.post("/api/refresh", headers={"X-Admin-Token": "slaptas"}).status_code == 202


def test_refresh_429_after_recent_successful_sync(client, conn, monkeypatch):
    """V4: < 15 min. nuo sėkmingos kainų sinchronizacijos -> 429."""
    monkeypatch.setattr(run_all, "sync_all", lambda conn: {"osm": None, "prices": {}})
    conn.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
                 "VALUES ('ena', 'LT', ?, ?, 'ok')", (ago(minutes=6), ago(minutes=5)))
    conn.commit()
    r = client.post("/api/refresh")
    assert r.status_code == 429
    assert "prieš 5 min." in r.json()["detail"] and "po 10 min." in r.json()["detail"]
    assert int(r.headers["Retry-After"]) == 600


def test_refresh_allowed_when_sync_older_than_15_min(client, conn, monkeypatch):
    monkeypatch.setattr(run_all, "sync_all", lambda conn: {"osm": None, "prices": {}})
    conn.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
                 "VALUES ('ena', 'LT', ?, ?, 'ok'), ('osm', 'LT', ?, ?, 'ok')",
                 (ago(minutes=20), ago(minutes=16), ago(minutes=2), ago(minutes=1)))
    conn.commit()
    assert client.post("/api/refresh").status_code == 202  # osm įrašas nesiskaito


def test_refresh_concurrent_requests_only_one_starts(client, monkeypatch):
    """V4: tikrinimas po lock'u – iš kelių vienalaikių užklausų paleidžiama tik viena."""
    release = threading.Event()

    def slow(conn):
        release.wait(5)
        return {"osm": None, "prices": {}}

    monkeypatch.setattr(run_all, "sync_all", slow)
    codes = []
    barrier = threading.Barrier(5)

    def worker():
        barrier.wait()
        codes.append(client.post("/api/refresh").status_code)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    release.set()
    assert codes.count(202) == 1 and all(c in (202, 409, 429) for c in codes)


def test_geocode_concurrency_limit_503(monkeypatch, conn):
    """V3: daugiau nei 3 laukiančios užklausos -> iškart GeocodeBusy (503)."""
    sem = threading.BoundedSemaphore(3)
    for _ in range(3):
        sem.acquire()
    monkeypatch.setattr(geo, "_slots", sem)
    monkeypatch.setattr(geo, "_fetch", lambda q: pytest.fail("neturėjo kviesti tinklo"))
    with pytest.raises(geo.GeocodeBusy):
        geo.geocode(conn, "Telšiai")


def test_geocode_busy_lock_timeout_503(db_path, monkeypatch):
    monkeypatch.setattr(geo, "LOCK_WAIT_S", 0.05)
    monkeypatch.setattr(geo, "_fetch", lambda q: [])
    geo._lock.acquire()
    try:
        with TestClient(main.create_app()) as c:
            r = c.get("/api/geocode", params={"q": "Tauragė"})
            assert r.status_code == 503 and "perkrauta" in r.json()["detail"]
    finally:
        geo._lock.release()


def test_geocode_constants():
    assert geo.LOCK_WAIT_S == 3.0 and geo.MAX_WAITING == 3
    assert geo.TIMEOUT.read == 5.0 and geo.TIMEOUT.connect == 3.0


def test_geocode_negative_cache(client, monkeypatch):
    """S2: „nerasta“ kešuojama – antras kvietimas neina į tinklą."""
    calls = []
    monkeypatch.setattr(geo, "_fetch", lambda q: calls.append(q) or [])
    monkeypatch.setattr(geo, "_sleep", lambda s: None)
    for _ in range(3):
        assert client.get("/api/geocode", params={"q": "Xyzzy kaimas"}).status_code == 404
    assert calls == ["xyzzy kaimas"]
    # pasibaigus TTL – vėl klausiama
    monkeypatch.setattr(geo, "NEGATIVE_TTL_S", -1)
    assert client.get("/api/geocode", params={"q": "Xyzzy kaimas"}).status_code == 404
    assert len(calls) == 2


def test_geocode_negative_cache_bounded(monkeypatch):
    monkeypatch.setattr(geo, "NEGATIVE_MAX", 3)
    geo.clear_negative_cache()
    for q in "abcde":
        geo._remember_negative(q)
    assert list(geo._negative) == ["c", "d", "e"]
    geo.clear_negative_cache()


def test_status_last_attempt_has_no_error_text(client, conn):
    """S4: /api/status neatskleidžia klaidų teksto."""
    db.log_sync(conn, "ena", "LT", ago(minutes=5), "error", message="/home/x/secret: timeout")
    la = client.get("/api/status").json()["last_attempt"]
    assert set(la) == {"job", "status", "finished_at"}


def test_permissions_policy_header(client):
    assert client.get("/api/status").headers["permissions-policy"] == "geolocation=(self)"
    assert "content-security-policy" not in client.get("/api/status").headers


def test_docs_only_with_debug(db_path, monkeypatch):
    """S6: /api/docs ir openapi tik su KURO_DEBUG=1."""
    monkeypatch.delenv("KURO_DEBUG", raising=False)
    with TestClient(main.create_app()) as c:
        assert c.get("/api/docs").status_code == 404
        assert c.get("/api/openapi.json").status_code == 404
    monkeypatch.setenv("KURO_DEBUG", "1")
    with TestClient(main.create_app()) as c:
        assert c.get("/api/docs").status_code == 200
        assert c.get("/api/openapi.json").status_code == 200


@pytest.mark.parametrize("ids", ["١,٢", "1,²", "+1", "1_000", " 1 , 0x2", "1e3",
                                 "99999999999999999999"])
def test_batch_only_ascii_digits(client, ids):
    """S9: tik ASCII skaitmenys (int() priimtų '١', '+1', '1_000')."""
    r = client.get("/api/stations/batch", params={"ids": ids})
    assert r.status_code == 400


def test_cors_capacitor(client):
    r = client.get("/api/status", headers={"Origin": "capacitor://localhost"})
    assert r.headers["access-control-allow-origin"] == "capacitor://localhost"
    pre = client.options("/api/nearby", headers={
        "Origin": "capacitor://localhost", "Access-Control-Request-Method": "GET"})
    assert pre.status_code == 200
    assert "GET" in pre.headers["access-control-allow-methods"]
    evil = client.get("/api/status", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers
    bad = client.options("/api/refresh", headers={
        "Origin": "capacitor://localhost", "Access-Control-Request-Method": "DELETE"})
    assert bad.status_code == 400


def test_cors_extra_origins(db_path, monkeypatch):
    monkeypatch.setenv("KURO_CORS_ORIGINS", "https://kuras.example.lt, http://192.168.1.5:8000")
    with TestClient(main.create_app()) as c:
        r = c.get("/api/status", headers={"Origin": "http://192.168.1.5:8000"})
        assert r.headers["access-control-allow-origin"] == "http://192.168.1.5:8000"


def test_security_headers(client):
    r = client.get("/api/status")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"] == "no-store"


def test_unknown_api_route_json_404(client):
    r = client.get("/api/nera")
    assert r.status_code == 404 and r.json() == {"detail": "API maršrutas nerastas."}


def test_static_frontend(db_path, tmp_path, monkeypatch):
    # be index.html serveris nelūžta
    empty = tmp_path / "fe_empty"
    empty.mkdir()
    monkeypatch.setattr(main, "FRONTEND_DIR", str(empty))
    with TestClient(main.create_app()) as c:
        r = c.get("/")
        assert r.status_code == 404 and r.json()["detail"] == "Nerasta."
        assert c.get("/api/status").status_code == 200
    # su index.html – pateikiamas, API maršrutai turi pirmenybę
    fe = tmp_path / "fe"
    fe.mkdir()
    (fe / "index.html").write_text("<h1>Kuro Sargas</h1>", encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIR", str(fe))
    with TestClient(main.create_app()) as c:
        r = c.get("/")
        assert r.status_code == 200 and "Kuro Sargas" in r.text
        assert r.headers["x-content-type-options"] == "nosniff"
        assert c.get("/api/status").headers["content-type"].startswith("application/json")
    # katalogo nėra visai
    monkeypatch.setattr(main, "FRONTEND_DIR", str(tmp_path / "nera"))
    with TestClient(main.create_app()) as c:
        assert c.get("/api/status").status_code == 200


# --------------------------------------------------------------------------
# Realus tinklas (paleisti: pytest -m network)
# --------------------------------------------------------------------------
@pytest.mark.network
def test_real_nominatim_vilnius(client):
    geo._last_call = 0.0
    r = client.get("/api/geocode", params={"q": "Vilnius"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert 54.5 < d["lat"] < 54.9 and 25.0 < d["lon"] < 25.5
    assert d["cached"] is False
    assert client.get("/api/geocode", params={"q": "vilnius"}).json()["cached"] is True
