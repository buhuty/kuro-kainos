"""Fallback / atsparumo testai be tinklo (papildo tests/test_scrapers.py).

Jau padengta test_scrapers.py ir čia nedubliuojama: OSM 1-as veidrodis 504 ->
2-as (per fetch_json mock'ą), OSM 429 -> duomenys lieka, Waze 403 sustabdymas,
ENA 503 -> sync_log error, fetch_json 5xx kartojimas / Retry-After / 403.
Čia – visas HTTP kelias per httpx.MockTransport, ribotas kartojimas, timeout'ai,
regionų izoliacija ENA ir OSM, run_all šaltinių izoliacija.
"""
import email.utils
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx
import pytest

from backend import database as db
from backend.scrapers import ena_prices, http_util, osm_stations, run_all, waze_prices
from backend.scrapers.geo import REGIONS, split_bbox

VILNIUS_BBOX = REGIONS["vilnius"]
OSM_OK = {"elements": [{"type": "node", "id": 42, "lat": 54.70, "lon": 25.30,
                        "tags": {"amenity": "fuel", "brand": "Neste"}}]}


@pytest.fixture
def conn():
    c = db.get_connection(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture
def slept(monkeypatch):
    calls = []
    monkeypatch.setattr(http_util, "_sleep", calls.append)
    return calls


@pytest.fixture
def mock_http(monkeypatch):
    """Pakeičia httpx.Client http_util viduje į MockTransport klientą.

    Grąžina funkciją set_handler(handler) ir užklausų sąrašą.
    """
    state = {"handler": None, "requests": []}
    real_client = httpx.Client

    def factory(*a, **kw):
        def handler(req):
            state["requests"].append(req)
            return state["handler"](req)
        kw.pop("transport", None)
        return real_client(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(http_util.httpx, "Client", factory)

    def set_handler(h):
        state["handler"] = h
    set_handler.requests = state["requests"]
    return set_handler


def _seed(conn):
    sid = db.upsert_station(conn, "node/1", "Neste", "Neste", None, "Vilnius", 54.70, 25.30)
    db.upsert_price(conn, sid, "95", 1.599, "2026-12-15T08:00:00Z", "ena")
    db.upsert_price(conn, sid, "D", 1.499, "2026-12-15T08:00:00Z", "ena")
    conn.commit()
    return sid


def _snapshot(conn):
    return {
        "stations": conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0],
        "prices": [tuple(r) for r in conn.execute(
            "SELECT station_id, fuel, price, prev_price FROM current_prices ORDER BY 1, 2")],
        "history": conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0],
    }


def _host(req):
    return urlparse(str(req.url)).netloc


# ---------------------------------------------------------------- Overpass veidrodžiai
def test_overpass_504_full_http_path_uses_second_mirror(conn, mock_http, slept):
    first = _host(httpx.Request("POST", osm_stations.OVERPASS_MIRRORS[0]))

    def handler(req):
        assert req.method == "POST" and b"amenity" in req.content
        assert req.headers["User-Agent"] == http_util.USER_AGENT
        if _host(req) == first:
            return httpx.Response(504)
        return httpx.Response(200, json=OSM_OK)

    mock_http(handler)
    st = osm_stations.sync_osm_stations(conn, bbox=VILNIUS_BBOX, region="vilnius")
    hosts = [_host(r) for r in mock_http.requests]
    # 1-as veidrodis: 1 užklausa + 1 pakartojimas (retries=1), tada 2-as veidrodis
    assert hosts.count(first) == 2 and len(hosts) == 3
    assert hosts[-1] == _host(httpx.Request("POST", osm_stations.OVERPASS_MIRRORS[1]))
    assert st["status"] == "ok" and st["upserted"] == 1
    assert len(slept) == 2  # 1 backoff + 1 mandagi pauzė tarp veidrodžių


def test_overpass_all_mirrors_fail_keeps_data(conn, monkeypatch, slept):
    sid = _seed(conn)
    before = _snapshot(conn)
    calls = []

    def fake(url, **kw):
        calls.append(url)
        raise http_util.HttpError("HTTP 504", 504, url)

    monkeypatch.setattr(http_util, "fetch_json", fake)
    st = osm_stations.sync_osm_stations(conn, bbox=VILNIUS_BBOX, region="vilnius")
    assert calls == list(osm_stations.OVERPASS_MIRRORS)
    assert st["status"] == "error" and "Visi Overpass" in st["error"]
    assert _snapshot(conn) == before and sid
    log = conn.execute("SELECT status, region FROM sync_log").fetchall()
    assert [tuple(r) for r in log] == [("error", "vilnius")]


@pytest.mark.parametrize("bad", [
    {"remark": "runtime error: Query timed out", "elements": []},
    {"no_elements": True},
    ["not", "a", "dict"],
])
def test_overpass_bad_payload_tries_next_mirror(conn, monkeypatch, bad):
    calls = []

    def fake(url, **kw):
        calls.append(url)
        return bad if len(calls) == 1 else OSM_OK

    monkeypatch.setattr(http_util, "fetch_json", fake)
    monkeypatch.setattr(http_util, "_sleep", lambda s: None)
    st = osm_stations.sync_osm_stations(conn, bbox=VILNIUS_BBOX)
    assert st["status"] == "ok" and len(calls) == 2


def test_overpass_empty_result_is_error(conn, monkeypatch):
    # S10: 0 degalinių – Overpass/užklausos problema, todėl 'error' (anksčiau 'partial').
    monkeypatch.setattr(http_util, "fetch_json", lambda url, **kw: {"elements": []})
    st = osm_stations.sync_osm_stations(conn, bbox=VILNIUS_BBOX)
    assert st["status"] == "error"
    assert conn.execute("SELECT status FROM sync_log").fetchone()[0] == "error"


def test_osm_one_region_error_does_not_stop_others(conn, monkeypatch, slept):
    calls = {"n": 0}

    def fake(url, **kw):
        calls["n"] += 1
        # Pirmo regiono visi 3 veidrodžiai nepavyksta, antrasis – ok.
        if calls["n"] <= len(osm_stations.OVERPASS_MIRRORS):
            raise http_util.HttpError("ReadTimeout", None, url)
        return {"elements": [{"type": "node", "id": 7, "lat": 54.90, "lon": 23.90,
                              "tags": {"amenity": "fuel", "brand": "Viada"}}]}

    monkeypatch.setattr(http_util, "fetch_json", fake)
    res = osm_stations.sync_regions(conn, ["vilnius", "kaunas"])
    assert [r["status"] for r in res] == ["error", "ok"]
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 1
    log = [tuple(r) for r in conn.execute("SELECT region, status FROM sync_log ORDER BY id")]
    assert log == [("vilnius", "error"), ("kaunas", "ok")]


# ---------------------------------------------------------------- 429 / Retry-After / timeout
def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_429_retry_after_is_bounded(slept):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(429, headers={"Retry-After": "3"})

    with pytest.raises(http_util.HttpError) as e:
        http_util.fetch_json("https://x.test", retries=2, client=_client(handler))
    assert e.value.status == 429 and e.value.retryable
    assert n["c"] == 3  # 1 + 2 pakartojimai, ne begalinis ciklas
    # S1: pauzė = max(backoff, Retry-After): max(2, 3)=3, max(4, 3)=4 (+jitter)
    assert len(slept) == 2 and 3 <= slept[0] <= 4 and 4 <= slept[1] <= 5


def test_429_huge_retry_after_fails_fast(slept):
    # S1: Retry-After > MAX_RETRY_AFTER -> iškart HttpError, be laukimo ir kartojimo.
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(429, headers={"Retry-After": "86400"})

    with pytest.raises(http_util.HttpError) as e:
        http_util.fetch_json("https://x.test", client=_client(handler))
    assert e.value.status == 429 and not e.value.retryable
    assert n["c"] == 1 and slept == []


def test_429_retry_after_http_date(slept):
    when = email.utils.format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10),
                                       usegmt=True)
    resp = iter([httpx.Response(429, headers={"Retry-After": when}),
                 httpx.Response(200, json=[])])
    assert http_util.fetch_json("https://x.test", client=_client(lambda r: next(resp))) == []
    assert 5 <= slept[0] <= 11


def test_429_without_retry_after_uses_exponential_backoff(slept):
    with pytest.raises(http_util.HttpError):
        http_util.fetch_json("https://x.test", retries=3,
                             client=_client(lambda r: httpx.Response(429)))
    assert len(slept) == 3
    assert 2 <= slept[0] <= 3 and 4 <= slept[1] <= 5 and 8 <= slept[2] <= 9


def test_timeout_is_retried_then_ok(slept):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        if n["c"] == 1:
            raise httpx.ReadTimeout("timed out", request=req)
        return httpx.Response(200, json={"a": 1})

    assert http_util.fetch_json("https://x.test", client=_client(handler)) == {"a": 1}
    assert n["c"] == 2 and len(slept) == 1


@pytest.mark.parametrize("status", [400, 404])
def test_4xx_not_retried(slept, status):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(status)

    with pytest.raises(http_util.HttpError) as e:
        http_util.fetch_json("https://x.test", client=_client(handler))
    assert e.value.status == status and n["c"] == 1 and slept == []


def test_invalid_json_raises_http_error(slept):
    with pytest.raises(http_util.HttpError):
        http_util.fetch_json("https://x.test",
                             client=_client(lambda r: httpx.Response(200, text="<html>")))
    assert slept == []


# ---------------------------------------------------------------- ENA
ENA_TWO_CITIES = {"data": [
    {"company": {"name": "UAB Neste Lietuva"}, "gas_station_name": "Neste",
     "address": "Vilnius, Kalvarijų g. 1", "latitude": 54.7001, "longitude": 25.3001,
     "prices": {"benzinas_95": {"price": 1.579, "submitted_at": "2026-12-16 10:00:00"}}},
    {"company": {"name": "UAB Viada LT"}, "gas_station_name": "VIADA",
     "address": "Kaunas, Savanorių pr. 1", "latitude": 54.90, "longitude": 23.90,
     "prices": {"dyzelinas": {"price": 1.459, "submitted_at": "2026-12-16 10:00:00"}}},
]}


def test_ena_timeout_keeps_existing_data(conn, mock_http, slept):
    _seed(conn)
    before = _snapshot(conn)

    def handler(req):
        raise httpx.ConnectTimeout("timeout", request=req)

    mock_http(handler)
    res = ena_prices.sync_prices(conn, ["vilnius"])
    assert res["status"] == "error" and "ConnectTimeout" in res["error"]
    assert len(mock_http.requests) == 4  # 1 + 3 pakartojimai
    assert _snapshot(conn) == before
    row = conn.execute("SELECT job, region, status FROM sync_log").fetchone()
    assert tuple(row) == ("ena", "vilnius", "error")


def test_ena_one_region_db_error_does_not_stop_others(conn, monkeypatch):
    _seed(conn)
    real = ena_prices.store_stations
    calls = {"n": 0}

    def flaky(c, stations):
        calls["n"] += 1
        if calls["n"] == 1:
            real(c, stations)  # dalinis įrašas, kuris turi būti atšauktas
            raise RuntimeError("disk I/O error")
        return real(c, stations)

    monkeypatch.setattr(ena_prices, "store_stations", flaky)
    res = ena_prices.sync_prices(conn, ["vilnius", "kaunas"], fetch=lambda: ENA_TWO_CITIES)
    assert res["regions"]["vilnius"]["status"] == "error"
    assert res["regions"]["kaunas"]["status"] == "ok"
    assert res["status"] == "partial"
    # Vilniaus pakeitimai atšaukti -> sena kaina lieka
    row = conn.execute("SELECT price, prev_price FROM current_prices WHERE fuel='95'").fetchone()
    assert (row["price"], row["prev_price"]) == (1.599, None)
    assert conn.execute("SELECT COUNT(*) FROM current_prices WHERE fuel='D'").fetchone()[0] == 2
    log = [tuple(r) for r in conn.execute("SELECT region, status FROM sync_log ORDER BY id")]
    assert log == [("vilnius", "error"), ("kaunas", "ok")]


def test_ena_malformed_payload_logged(conn):
    _seed(conn)
    before = _snapshot(conn)
    res = ena_prices.sync_prices(conn, None, fetch=lambda: {"unexpected": 1})
    assert res["status"] == "error"
    assert _snapshot(conn) == before


def test_ena_region_without_prices_is_partial(conn):
    res = ena_prices.sync_prices(conn, ["klaipeda"], fetch=lambda: ENA_TWO_CITIES)
    assert res["regions"]["klaipeda"]["status"] == "partial" and res["status"] == "partial"


def test_ena_same_data_twice_no_history_dup(conn):
    ena_prices.sync_prices(conn, None, fetch=lambda: ENA_TWO_CITIES)
    h1 = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    s1 = conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
    ena_prices.sync_prices(conn, None, fetch=lambda: json.loads(json.dumps(ENA_TWO_CITIES)))
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == h1 == 2
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == s1


# ---------------------------------------------------------------- Waze
def test_waze_timeout_keeps_data_and_continues(conn):
    _seed(conn)
    before = _snapshot(conn)
    calls = []

    def fetch(tile):
        calls.append(tile)
        raise http_util.HttpError("ReadTimeout: timed out", None, "x")

    res = waze_prices.sync_prices(conn, ["vilnius", "kaunas"], fetch=fetch, pause=lambda: None)
    n_tiles = len(list(split_bbox(REGIONS["vilnius"], waze_prices.TILE_MAX_DEG))) + \
        len(list(split_bbox(REGIONS["kaunas"], waze_prices.TILE_MAX_DEG)))
    # timeout != 403 -> kitas regionas bandomas, bet S3: po MAX_CONSECUTIVE_ERRORS
    # bet kokių klaidų iš eilės sustojama (anksčiau – visos plytelės).
    assert n_tiles > waze_prices.MAX_CONSECUTIVE_ERRORS
    assert len(calls) == waze_prices.MAX_CONSECUTIVE_ERRORS
    assert any(tile[0] >= 54.83 for tile in calls)  # Kaunas vis tiek bandytas
    assert res["status"] == "error"
    assert _snapshot(conn) == before
    log = [tuple(r) for r in conn.execute("SELECT region, status FROM sync_log ORDER BY id")]
    assert log == [("vilnius", "error"), ("kaunas", "error")]


def test_waze_timeout_resets_403_streak(conn):
    seq = iter([403, None, 403, 403])
    calls = []

    def fetch(tile):
        calls.append(tile)
        raise http_util.HttpError("x", next(seq), "x")

    waze_prices.sync_prices(conn, ["vilnius"], fetch=fetch, pause=lambda: None)
    assert len(calls) == 4  # 403, timeout (nuresetina), 403, 403 -> stop po 4-os


def test_waze_pause_between_requests(conn):
    pauses = []
    waze_prices.sync_prices(conn, ["vilnius"], fetch=lambda t: {"venues": []},
                            pause=lambda: pauses.append(1))
    n = len(list(split_bbox(REGIONS["vilnius"], waze_prices.TILE_MAX_DEG)))
    assert len(pauses) == n - 1  # pauzė tarp kiekvienos užklausos, ne prieš pirmą


def test_waze_real_fetch_tile_403_via_http(conn, mock_http, slept):
    mock_http(lambda req: httpx.Response(403, text="Forbidden"))
    res = waze_prices.sync_prices(conn, ["vilnius", "kaunas"], pause=lambda: None)
    assert len(mock_http.requests) == waze_prices.MAX_CONSECUTIVE_BLOCKS
    req = mock_http.requests[0]
    assert req.headers["Referer"].startswith("https://www.waze.com/")
    assert {"top", "bottom", "left", "right"} <= set(req.url.params.keys())
    assert res["status"] == "error" and slept == []


# ---------------------------------------------------------------- run_all
def test_sync_all_price_source_exception_isolated(conn, monkeypatch):
    monkeypatch.setattr(run_all.osm_stations, "sync_regions", lambda c, r: [{"status": "ok"}])
    seen = []

    def ena_boom(c, r):
        seen.append("ena")
        raise RuntimeError("ENA down")

    def waze_ok(c, r):
        seen.append("waze")
        return {"status": "error", "prices": 0}

    monkeypatch.setitem(run_all.PRICE_SOURCES, "ena", ena_boom)
    monkeypatch.setitem(run_all.PRICE_SOURCES, "waze", waze_ok)
    res = run_all.sync_all(conn, ["vilnius"], "ena,waze")
    assert seen == ["ena", "waze"]
    assert res["prices"]["ena"]["status"] == "error" and "ENA down" in res["prices"]["ena"]["error"]
    assert res["prices"]["waze"]["status"] == "error"


def test_sync_all_skips_fresh_osm(conn, monkeypatch):
    db.upsert_station(conn, "node/1", "X", "Neste", None, None, 54.7, 25.3)
    db.log_sync(conn, "osm", "LT", db.utcnow_iso(), "ok", 1)
    monkeypatch.setattr(run_all.osm_stations, "sync_regions",
                        lambda c, r: pytest.fail("OSM neturėjo būti kviečiamas"))
    monkeypatch.setitem(run_all.PRICE_SOURCES, "ena", lambda c, r: {"status": "ok"})
    res = run_all.sync_all(conn, None, ["ena"])
    assert str(res["osm"]).startswith("skipped")


def test_osm_needs_refresh_after_7_days(conn):
    db.upsert_station(conn, "node/1", "X", "Neste", None, None, 54.7, 25.3)
    db.log_sync(conn, "osm", "LT", db.utcnow_iso(), "ok", 1)
    now = datetime.now(timezone.utc)
    assert not run_all.osm_needs_refresh(conn, now)
    assert run_all.osm_needs_refresh(conn, now + timedelta(days=8))


def test_configured_sources_rejects_unknown():
    with pytest.raises(ValueError):
        run_all.configured_sources("ena,gasbuddy")
    assert run_all.configured_sources(" ENA , waze ") == ["ena", "waze"]
