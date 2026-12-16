"""Surinkėjų testai be tinklo (parseriai, normalizavimas, fallback, backoff)."""
import json
import sqlite3
import os

import httpx
import pytest

from backend import database as db
from backend.scrapers import ena_prices, http_util, osm_stations, run_all, waze_prices
from backend.scrapers.geo import nearest_city, normalize_brand, resolve_regions, split_bbox

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture
def conn():
    c = db.get_connection(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(http_util, "_sleep", lambda s: None)


# ---------------------------------------------------------------- brand / geo
@pytest.mark.parametrize("tags,expected", [
    ({"brand": "Circle K"}, "Circle K"),
    ({"name": "Statoil Žirmūnai"}, "Circle K"),
    ({"name": "LUKOIL"}, "Viada"),
    ({"brand": "VIADA LT"}, "Viada"),
    ({"operator": "AB Orlen Lietuva", "name": "Ventus"}, "Orlen"),
    ({"name": "Baltic Petroleum"}, "Baltic Petroleum"),
    ({"name": "Emsi"}, "EMSI"),
    ({"name": "Alauša"}, "Alauša"),
    ({"name": "ALAUSA degalinė"}, "Alauša"),
    ({"brand": "Neste"}, "Neste"),
    ({"name": "degalinė"}, "Kita"),
    ({}, "Kita"),
    ({"name": "jono kuras"}, "Jono Kuras"),
])
def test_normalize_brand(tags, expected):
    assert normalize_brand(tags) == expected


def test_nearest_city():
    assert nearest_city(54.70, 25.30) == "Vilnius"
    assert nearest_city(55.30, 26.80) is None  # toli nuo bet kurio miesto


def test_regions_and_tiles():
    assert "vilnius" in resolve_regions(["Vilnius"])
    with pytest.raises(ValueError):
        resolve_regions(["atlantida"])
    tiles = list(split_bbox((54.57, 25.02, 54.83, 25.48), 0.25))
    assert len(tiles) == 2 * 2
    assert tiles[0][0] == 54.57 and tiles[-1][3] == 25.48


# ---------------------------------------------------------------- OSM
def test_parse_osm_elements():
    data = {"elements": [
        {"type": "node", "id": 1, "lat": 54.7, "lon": 25.3,
         "tags": {"amenity": "fuel", "brand": "Neste", "addr:street": "Kalvarijų g.",
                  "addr:housenumber": "1", "addr:city": "Vilnius"}},
        {"type": "way", "id": 2, "center": {"lat": 54.69, "lon": 25.25},
         "tags": {"amenity": "fuel", "name": "Statoil"}},
        {"type": "node", "id": 3, "lat": 54.6, "lon": 25.1,
         "tags": {"amenity": "fuel", "access": "private"}},
        {"type": "way", "id": 4, "tags": {"amenity": "fuel"}},
    ]}
    out = osm_stations.parse_osm_elements(data)
    assert [s["osm_id"] for s in out] == ["node/1", "way/2"]
    assert out[0]["address"] == "Kalvarijų g. 1" and out[0]["city"] == "Vilnius"
    assert out[1]["brand"] == "Circle K" and out[1]["city"] == "Vilnius"  # pagal artimiausią


def test_sync_osm_mirror_fallback(conn, monkeypatch):
    calls = []

    def fake_fetch(url, **kw):
        calls.append(url)
        if url == osm_stations.OVERPASS_MIRRORS[0]:
            raise http_util.HttpError("HTTP 504", 504, url)
        return {"elements": [{"type": "node", "id": 9, "lat": 54.7, "lon": 25.3,
                              "tags": {"amenity": "fuel", "brand": "Neste"}}]}

    monkeypatch.setattr(http_util, "fetch_json", fake_fetch)
    st = osm_stations.sync_osm_stations(conn, bbox=(54.6, 25.2, 54.8, 25.4))
    assert st["status"] == "ok" and st["upserted"] == 1 and len(calls) == 2


def test_sync_osm_error_keeps_data(conn, monkeypatch):
    db.upsert_station(conn, "node/1", "X", "Neste", None, "Vilnius", 54.7, 25.3)
    conn.commit()

    def boom(url, **kw):
        raise http_util.HttpError("HTTP 429", 429, url)

    monkeypatch.setattr(http_util, "fetch_json", boom)
    st = osm_stations.sync_osm_stations(conn)
    assert st["status"] == "error"
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM sync_log").fetchone()[0] == "error"


# ---------------------------------------------------------------- Waze
def _waze_sample():
    with open(os.path.join(FIXTURES, "waze_sample.json"), encoding="utf-8") as f:
        return json.load(f)


def test_parse_waze_venues():
    venues = parse = waze_prices.parse_waze_venues(_waze_sample())
    assert [v["venue_id"][-3:] for v in venues] == ["001", "002", "003"]
    ck = {p["fuel"]: p for p in parse[0]["prices"]}
    assert set(ck) == {"95", "98", "D", "LPG"}
    assert ck["D"]["updated_at_source"] == "2025-12-16T09:00:00Z"
    assert ck["95"]["price"] == 1.659
    assert parse[0]["brand"] == "Circle K" and parse[0]["city"] == "Vilnius"
    viada = {p["fuel"]: p["price"] for p in venues[1]["prices"]}
    assert viada == {"95": 1.649, "D": 1.979, "LPG": 0.969}
    assert venues[1]["brand"] == "Viada"
    # 0 ir 12.5 €/l atmesti, CNG ignoruojamas, venue lastUpdated paveldimas
    assert venues[2]["prices"] == [{"fuel": "95", "price": 1.599,
                                    "updated_at_source": "2025-12-14T08:13:20Z"}]


@pytest.mark.parametrize("raw,exp", [
    ("gas_95", "95"), ("95", "95"), ("Super 98", "98"), ("diesel", "D"), ("D", "D"),
    ("lpg", "LPG"), ("autogas", "LPG"), ("Premium", "98"), ("adblue", None), (None, None),
])
def test_map_fuel_type(raw, exp):
    assert waze_prices.map_fuel_type(raw) == exp


def test_epoch_to_iso():
    assert waze_prices.epoch_to_iso(1765872000000) == "2025-12-16T08:00:00Z"
    assert waze_prices.epoch_to_iso(1765872000) == "2025-12-16T08:00:00Z"
    assert waze_prices.epoch_to_iso("bad") is None


def test_waze_sync_matches_and_isolates_regions(conn):
    ck = db.upsert_station(conn, "node/1", "Circle K", "Circle K", None, "Vilnius",
                           54.7202, 25.2502)  # ~13 m nuo venue 001
    conn.commit()
    sample = _waze_sample()
    calls = {"n": 0}

    def fetch(tile):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_util.HttpError("HTTP 500", 500, "x")
        return sample

    res = waze_prices.sync_prices(conn, ["vilnius", "kaunas"], fetch=fetch, pause=lambda: None)
    assert res["regions"]["vilnius"]["status"] == "partial"
    assert res["regions"]["kaunas"]["status"] == "ok"  # vienos klaida nesustabdė kitų
    assert res["regions"]["kaunas"]["prices"] == 0  # Vilniaus venue ne Kauno bbox'e
    row = conn.execute("SELECT waze_id FROM stations WHERE id = ?", (ck,)).fetchone()
    assert row["waze_id"] == "176291234.1762978481.555001"
    assert conn.execute("SELECT COUNT(*) FROM current_prices WHERE station_id = ?",
                        (ck,)).fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM stations WHERE source = 'waze'").fetchone()[0] == 2


def test_waze_stops_after_403(conn):
    calls = {"n": 0}

    def fetch(tile):
        calls["n"] += 1
        raise http_util.HttpError("HTTP 403", 403, "x")

    res = waze_prices.sync_prices(conn, ["vilnius", "kaunas", "klaipeda"],
                                  fetch=fetch, pause=lambda: None)
    assert calls["n"] == waze_prices.MAX_CONSECUTIVE_BLOCKS
    assert res["status"] == "error"
    assert conn.execute("SELECT COUNT(*) FROM sync_log WHERE job='waze'").fetchone()[0] == 3


# ---------------------------------------------------------------- ENA
ENA_SAMPLE = {"data": [
    {"company": {"name": "UAB Viada LT"}, "gas_station_name": "VIADA LT",
     "municipality": "Vilniaus m. sav.", "address": "Vilnius, Ukmergės g. 1, 08101",
     "latitude": 54.70, "longitude": 25.28,
     "prices": {"benzinas_95": {"price": 1.599, "submitted_at": "2026-12-15 10:00:00"},
                "dyzelinas": {"price": 2.029, "submitted_at": "2026-07-15 10:00:00"},
                "snd": {"price": None, "submitted_at": None}}},
    {"company": {"name": "UAB X"}, "gas_station_name": "X", "address": "Kaunas, A g. 2",
     "latitude": "bad", "longitude": 23.9, "prices": {}},
]}


def test_parse_ena_timezone_and_address():
    out = ena_prices.parse_ena(ENA_SAMPLE)
    assert len(out) == 1
    s = out[0]
    assert s["brand"] == "Viada" and s["city"] == "Vilnius" and s["address"] == "Ukmergės g. 1"
    p = {x["fuel"]: x["updated_at_source"] for x in s["prices"]}
    assert p == {"95": "2026-12-15T08:00:00Z", "D": "2026-07-15T07:00:00Z"}  # žiema/vasara


def test_ena_sync_and_history(conn):
    osm = db.upsert_station(conn, "node/5", "Viada", "Viada", None, None, 54.7003, 25.2802)
    other = db.upsert_station(conn, "node/6", "Neste", "Neste", None, None, 54.7001, 25.2801)
    conn.commit()
    res = ena_prices.sync_prices(conn, ["vilnius"], fetch=lambda: ENA_SAMPLE)
    assert res["status"] == "ok" and res["prices"] == 2
    # Susieta su Viada (tas pats tinklas), ne su artimesne Neste
    assert conn.execute("SELECT COUNT(*) FROM current_prices WHERE station_id=?",
                        (osm,)).fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM current_prices WHERE station_id=?",
                        (other,)).fetchone()[0] == 0
    assert conn.execute("SELECT city FROM stations WHERE id=?", (osm,)).fetchone()[0] == "Vilnius"
    changed = json.loads(json.dumps(ENA_SAMPLE))
    changed["data"][0]["prices"]["benzinas_95"]["price"] = 1.579
    ena_prices.sync_prices(conn, None, fetch=lambda: changed)
    row = conn.execute("SELECT price, prev_price FROM current_prices WHERE station_id=? AND fuel='95'",
                       (osm,)).fetchone()
    assert (row["price"], row["prev_price"]) == (1.579, 1.599)
    assert conn.execute("SELECT COUNT(*) FROM price_history WHERE station_id=? AND fuel='95'",
                        (osm,)).fetchone()[0] == 2


def test_ena_fetch_error_logged(conn):
    def boom():
        raise http_util.HttpError("HTTP 503", 503, "x")
    res = ena_prices.sync_prices(conn, None, fetch=boom)
    assert res["status"] == "error"
    assert conn.execute("SELECT status FROM sync_log WHERE job='ena'").fetchone()[0] == "error"


# ---------------------------------------------------------------- http_util
def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_json_retries_on_5xx_then_ok():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        assert req.headers["User-Agent"] == http_util.USER_AGENT
        return httpx.Response(503) if n["c"] < 3 else httpx.Response(200, json={"ok": 1})

    assert http_util.fetch_json("https://x.test/a", client=_client(handler)) == {"ok": 1}
    assert n["c"] == 3


def test_fetch_json_no_retry_on_403():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(403)

    with pytest.raises(http_util.HttpError) as e:
        http_util.fetch_json("https://x.test/a", client=_client(handler))
    assert e.value.status == 403 and n["c"] == 1


def test_fetch_json_retry_after(monkeypatch):
    slept = []
    monkeypatch.setattr(http_util, "_sleep", slept.append)
    resp = iter([httpx.Response(429, headers={"Retry-After": "7"}),
                 httpx.Response(200, json=[1])])
    assert http_util.fetch_json("https://x.test", client=_client(lambda r: next(resp))) == [1]
    assert 7 <= slept[0] <= 8


def test_fetch_json_gives_up():
    with pytest.raises(http_util.HttpError):
        http_util.fetch_json("https://x.test", retries=2,
                             client=_client(lambda r: httpx.Response(502)))


# ---------------------------------------------------------------- run_all
def test_sync_all_isolation(conn, monkeypatch):
    monkeypatch.setattr(run_all.osm_stations, "sync_regions",
                        lambda c, r: (_ for _ in ()).throw(RuntimeError("osm down")))
    monkeypatch.setitem(run_all.PRICE_SOURCES, "ena", lambda c, r: {"status": "ok"})
    res = run_all.sync_all(conn, None, "ena")
    assert res["osm"]["status"] == "error" and res["prices"]["ena"]["status"] == "ok"
    assert run_all.osm_needs_refresh(conn)


def test_match_station_uses_name_when_brand_tag_differs(conn):
    from backend.scrapers.geo import match_station
    sid = db.upsert_station(conn, "way/1", "Jozita", "Ecoil", None, None, 54.70, 25.28)
    db.upsert_station(conn, "way/2", "Circle K", "Circle K", None, None, 54.7001, 25.2801)
    assert match_station(conn, 54.7002, 25.2802, "Jozita")["id"] == sid
    assert match_station(conn, 54.7002, 25.2802, "Neste") is None


# ---------------------------------------------------------------- audito pataisos
def test_ena_parse_bad_rows_isolated():
    data = {"data": [
        None, 5, {"latitude": True, "longitude": 25.0},
        {"company": "not-a-dict", "gas_station_name": 7, "address": ["x"],
         "latitude": 54.7, "longitude": 25.28, "prices": "bad"},
        {"company": {"name": "UAB Neste Lietuva"}, "gas_station_name": "Neste",
         "address": "Vilnius, A g. 1", "latitude": 54.71, "longitude": 25.29,
         "prices": {"benzinas_95": {"price": True}, "dyzelinas": {"price": [1]},
                    "snd": {"price": "0.959", "submitted_at": "2026-12-15 10:00:00"}}},
    ]}
    out = ena_prices.parse_ena(data)
    assert len(out) == 2
    assert out[0]["prices"] == [] and out[0]["brand"] == "Kita"
    assert out[1]["prices"] == [{"fuel": "LPG", "price": 0.959,
                                 "updated_at_source": "2026-12-15T08:00:00Z"}]


def test_ena_store_skips_bad_price(conn, monkeypatch):
    real = db.upsert_price

    def flaky(c, sid, fuel, *a, **kw):
        if fuel == "D":
            raise ValueError("boom")
        return real(c, sid, fuel, *a, **kw)

    monkeypatch.setattr(db, "upsert_price", flaky)
    res = ena_prices.sync_prices(conn, ["vilnius"], fetch=lambda: ENA_SAMPLE)
    r = res["regions"]["vilnius"]
    assert r["prices"] == 1 and r["skipped"] == 1 and r["status"] == "partial"


def test_waze_store_skips_bad_venue(conn, monkeypatch):
    venues = waze_prices.parse_waze_venues(_waze_sample())
    real = db.upsert_station

    def flaky(c, osm_id, *a, **kw):
        if osm_id.endswith("002"):
            raise sqlite3.IntegrityError("x")
        return real(c, osm_id, *a, **kw)

    monkeypatch.setattr(db, "upsert_station", flaky)
    st = waze_prices.store_venues(conn, venues)
    assert st["skipped"] == 1 and st["created"] == 2


def test_waze_dedup_overlapping_tiles(conn, monkeypatch):
    calls = []

    def fetch(tile):
        calls.append(tile)
        return _waze_sample()

    # "b" visiškai telpa "a" plytelėse -> jam naujų užklausų nedaroma.
    regions = {"a": (54.57, 25.02, 54.83, 25.48), "b": (54.60, 25.05, 54.69, 25.20)}
    monkeypatch.setattr(waze_prices, "resolve_regions", lambda r: regions)
    res = waze_prices.sync_prices(conn, None, fetch=fetch, pause=lambda: None)
    assert len(calls) == len(list(split_bbox(regions["a"], waze_prices.TILE_MAX_DEG)))
    assert res["tiles_deduplicated"] >= 1
    assert res["regions"]["b"]["status"] == "ok" and res["status"] == "ok"
    # tas pats venue kelis kartus (kiekviena plytelė grąžina tą patį) – įrašytas vieną kartą
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == 4 + 3 + 1


def test_waze_bool_and_scalar_categories():
    data = {"venues": [
        {"id": "1", "categories": "GAS_STATION", "lat": 54.7, "lon": 25.3,
         "prices": [{"fuelType": "95", "price": True},
                    {"fuelType": "diesel", "price": 1.9, "lastUpdated": True}]},
        {"id": True, "categories": ["GAS_STATION"], "lat": 54.7, "lon": 25.3,
         "prices": [{"fuelType": "95", "price": 1.6}]},
    ]}
    out = waze_prices.parse_waze_venues(data)
    assert len(out) == 1
    assert out[0]["prices"] == [{"fuel": "D", "price": 1.9, "updated_at_source": None}]
    assert waze_prices.epoch_to_iso(True) is None


def test_osm_skips_no_id_and_outside_lt():
    data = {"elements": [
        {"type": "node", "lat": 54.7, "lon": 25.3, "tags": {"amenity": "fuel"}},
        {"type": "node", "id": 2, "lat": 52.2, "lon": 21.0, "tags": {"amenity": "fuel"}},
        {"type": "node", "id": 3, "lat": 54.7, "lon": 25.3, "tags": {"amenity": "fuel"}},
    ]}
    assert [s["osm_id"] for s in osm_stations.parse_osm_elements(data)] == ["node/3"]


def test_fetch_json_decoding_error_not_retried():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        raise httpx.DecodingError("bad gzip")

    with pytest.raises(http_util.HttpError) as e:
        http_util.fetch_json("https://x.test", client=_client(handler))
    assert n["c"] == 1 and not e.value.retryable


def test_fetch_json_request_error_retried():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        if n["c"] == 1:
            raise httpx.RemoteProtocolError("reset")
        return httpx.Response(200, json={})

    assert http_util.fetch_json("https://x.test", client=_client(handler)) == {}
    assert n["c"] == 2


def test_user_agent_has_no_foreign_url():
    assert "github" not in http_util.USER_AGENT and "@" not in http_util.USER_AGENT


def test_env_price_sources_fallback(monkeypatch):
    monkeypatch.setenv("KURO_PRICE_SOURCES", "gasbuddy")
    assert run_all.configured_sources() == ["ena"]
    monkeypatch.setenv("KURO_PRICE_SOURCES", "ena,waze")
    assert run_all.configured_sources() == ["ena", "waze"]


def test_osm_refresh_prefers_lt_run(conn):
    from datetime import datetime, timedelta, timezone
    db.upsert_station(conn, "node/1", "X", "Neste", None, None, 54.7, 25.3)
    db.log_sync(conn, "osm", "vilnius", db.utcnow_iso(), "ok", 1)
    now = datetime.now(timezone.utc)
    assert not run_all.osm_needs_refresh(conn, now)  # nėra LT – bet kuris ok
    conn.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
                 "VALUES ('osm', 'LT', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'ok')")
    assert run_all.osm_needs_refresh(conn, now)  # LT paleidimas senas -> reikia


def test_exit_codes():
    assert http_util.exit_code(["ok", "ok"]) == 0
    assert http_util.exit_code(["error"]) == 1
    assert http_util.exit_code(["ok", "error"]) == 2
    assert run_all.exit_code_for({"osm": "skipped", "prices": {"ena": {"status": "ok"}}}) == 0
