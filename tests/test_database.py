"""DB sluoksnio testai: schema, degalinių upsert, kainų archyvavimas, artimiausia degalinė."""
import itertools
import sqlite3

import pytest

from backend import database as db
from backend.scrapers import http_util, osm_stations

TABLES = {"stations", "current_prices", "price_history", "geocode_cache", "sync_log"}


@pytest.fixture
def conn():
    c = db.get_connection(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture
def clock(monkeypatch):
    """Valdomas laikrodis: kiekvienas utcnow_iso() kvietimas – +1 min."""
    ticks = (f"2026-12-16T08:{m:02d}:00Z" for m in itertools.count())
    monkeypatch.setattr(db, "utcnow_iso", lambda: next(ticks))


@pytest.fixture
def station(conn):
    sid = db.upsert_station(conn, "node/1", "Neste Žirmūnai", "Neste", "Kalvarijų g. 1",
                            "Vilnius", 54.7000, 25.3000)
    conn.commit()
    return sid


def _count(conn, table, where="1=1", params=()):
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]


def _schema_objects(conn):
    return sorted(conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
        key=tuple)


# ---------------------------------------------------------------- schema
def test_schema_tables_and_indexes(conn):
    names = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    idx = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_stations_lat_lon", "idx_prices_fuel_price",
            "idx_history_station_fuel_time"} <= idx
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(current_prices)")}
    assert {"price", "prev_price", "updated_at_source", "checked_at"} <= cols


def test_init_db_idempotent_keeps_data(conn, station):
    db.upsert_price(conn, station, "D", 1.599, None, "test")
    conn.commit()
    before = _schema_objects(conn)
    db.init_db(conn)
    db.init_db(conn)
    assert [tuple(r) for r in _schema_objects(conn)] == [tuple(r) for r in before]
    assert _count(conn, "stations") == 1
    assert _count(conn, "current_prices") == 1
    assert _count(conn, "price_history") == 1


def test_init_db_idempotent_on_file(tmp_path):
    path = str(tmp_path / "k.db")
    c1 = db.get_connection(path)
    db.init_db(c1)
    db.upsert_station(c1, "node/1", "X", "Neste", None, None, 54.7, 25.3)
    c1.commit()
    c1.close()
    c2 = db.get_connection(path)
    db.init_db(c2)
    assert _count(c2, "stations") == 1
    assert c2.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c2.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    c2.close()


# ---------------------------------------------------------------- stations
def test_upsert_station_updates_without_duplicates(conn, clock):
    sid = db.upsert_station(conn, "node/1", "Senas", "Neste", "A g. 1", "Vilnius", 54.7, 25.3)
    created = conn.execute("SELECT created_at FROM stations WHERE id=?", (sid,)).fetchone()[0]
    sid2 = db.upsert_station(conn, "node/1", "Naujas", None, None, None, 54.7001, 25.3001)
    assert sid2 == sid
    assert _count(conn, "stations") == 1
    row = conn.execute("SELECT * FROM stations WHERE id=?", (sid,)).fetchone()
    assert row["name"] == "Naujas"
    # None neperrašo esamų reikšmių
    assert (row["brand"], row["address"], row["city"]) == ("Neste", "A g. 1", "Vilnius")
    assert (row["lat"], row["lon"]) == (54.7001, 25.3001)
    assert row["created_at"] == created and row["updated_at"] > created


def test_upsert_station_by_waze_id(conn):
    a = db.upsert_station(conn, None, "W", None, None, None, 54.7, 25.3, source="waze",
                          waze_id="w1")
    b = db.upsert_station(conn, None, "W2", None, None, None, 54.7, 25.3, source="waze",
                          waze_id="w1")
    assert a == b and _count(conn, "stations") == 1


def test_upsert_station_requires_id(conn):
    with pytest.raises(ValueError):
        db.upsert_station(conn, None, "X", None, None, None, 54.7, 25.3)


def test_upsert_station_duplicate_waze_id_falls_back(conn):
    db.upsert_station(conn, "node/1", "A", None, None, None, 54.7, 25.3, waze_id="w1")
    sid = db.upsert_station(conn, "node/2", "B", None, None, None, 54.8, 25.3, waze_id="w1")
    row = conn.execute("SELECT waze_id FROM stations WHERE id=?", (sid,)).fetchone()
    assert row["waze_id"] is None and _count(conn, "stations") == 2


def test_station_coordinate_check(conn):
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_station(conn, "node/x", "X", None, None, None, 95.0, 25.3)


# ---------------------------------------------------------------- prices / archyvas
def _price_row(conn, sid, fuel):
    return conn.execute("SELECT * FROM current_prices WHERE station_id=? AND fuel=?",
                        (sid, fuel)).fetchone()


def test_upsert_price_new_unchanged_changed(conn, station, clock):
    sid = station
    # new
    assert db.upsert_price(conn, sid, "95", 1.599, "2026-12-15T08:00:00Z", "ena") == "new"
    r = _price_row(conn, sid, "95")
    assert r["prev_price"] is None and r["price"] == 1.599
    assert _count(conn, "price_history") == 1
    hist = conn.execute("SELECT * FROM price_history").fetchone()
    assert hist["recorded_at"] == "2026-12-15T08:00:00Z" and hist["source"] == "ena"
    checked1 = r["checked_at"]

    # tokia pati kaina -> unchanged, istorija nedidėja, checked_at atnaujinamas
    assert db.upsert_price(conn, sid, "95", 1.599, "2026-12-16T08:00:00Z", "ena") == "unchanged"
    r = _price_row(conn, sid, "95")
    assert _count(conn, "price_history") == 1
    assert r["checked_at"] > checked1
    assert r["updated_at_source"] == "2026-12-16T08:00:00Z"  # naujesnis šaltinio laikas
    assert r["prev_price"] is None
    checked2 = r["checked_at"]

    # skirtumas mažesnis nei epsilon -> vis dar unchanged
    assert db.upsert_price(conn, sid, "95", 1.5994, None, "ena") == "unchanged"
    r = _price_row(conn, sid, "95")
    assert _count(conn, "price_history") == 1 and r["checked_at"] > checked2
    assert r["updated_at_source"] == "2026-12-16T08:00:00Z"  # None neperrašo

    # pasikeitusi kaina -> changed, prev_price teisingas, history 2
    # (V4: laikas > now+10 min būtų nukirptas iki now, todėl 08:05, ne 10:00)
    assert db.upsert_price(conn, sid, "95", 1.579, "2026-12-16T08:05:00Z", "ena") == "changed"
    r = _price_row(conn, sid, "95")
    assert (r["price"], r["prev_price"]) == (1.579, 1.599)
    assert r["updated_at_source"] == "2026-12-16T08:05:00Z"
    prices = [x[0] for x in conn.execute(
        "SELECT price FROM price_history WHERE station_id=? AND fuel='95' ORDER BY id", (sid,))]
    assert prices == [1.599, 1.579]

    # dar vienas pokytis -> prev_price = ankstesnė (ne pirmoji) kaina
    assert db.upsert_price(conn, sid, "95", 1.619, None, "ena") == "changed"
    r = _price_row(conn, sid, "95")
    assert (r["price"], r["prev_price"]) == (1.619, 1.579)
    assert r["updated_at_source"] == "2026-12-16T08:05:00Z"  # V1: None neištrina laiko
    assert _count(conn, "price_history") == 3
    assert _count(conn, "current_prices") == 1


def test_unchanged_older_source_time_not_applied(conn, station):
    # Praeities datos (V4: ateities laikas būtų nukirptas iki dabar).
    db.upsert_price(conn, station, "D", 1.5, "2026-01-16T08:00:00Z", "ena")
    db.upsert_price(conn, station, "D", 1.5, "2026-01-10T08:00:00Z", "ena")
    assert _price_row(conn, station, "D")["updated_at_source"] == "2026-01-16T08:00:00Z"


def test_history_recorded_at_defaults_to_now(conn, station, clock):
    db.upsert_price(conn, station, "LPG", 0.799, None, "waze")
    rec = conn.execute("SELECT recorded_at FROM price_history").fetchone()[0]
    assert rec.startswith("2026-12-16T08:")


def test_fuels_are_independent(conn, station):
    for fuel in db.FUELS:
        assert db.upsert_price(conn, station, fuel, 1.5, None, "t") == "new"
    assert _count(conn, "current_prices") == 4 and _count(conn, "price_history") == 4


@pytest.mark.parametrize("fuel,price", [
    ("100", 1.5), ("d", 1.5), ("", 1.5), ("95", 0), ("95", -1.2),
    ("95", float("nan")), ("95", float("inf")), ("95", "abc"),
])
def test_upsert_price_invalid(conn, station, fuel, price):
    with pytest.raises(ValueError):
        db.upsert_price(conn, station, fuel, price, None, "t")
    assert _count(conn, "current_prices") == 0 and _count(conn, "price_history") == 0


def test_upsert_price_unknown_station_fk(conn):
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_price(conn, 9999, "95", 1.5, None, "t")


# ---------------------------------------------------------------- find_nearest_station
def _offset_north(lat, metres):
    return lat + metres / 111_195.0  # 1° platumos ≈ 111.195 km (R=6371.0088)


def test_find_nearest_station_150m_threshold(conn, station):
    lat, lon = 54.7000, 25.3000
    assert db.find_nearest_station(conn, lat, lon)["id"] == station
    assert db.find_nearest_station(conn, _offset_north(lat, 140), lon)["id"] == station
    assert db.find_nearest_station(conn, _offset_north(lat, 160), lon) is None
    d = db.haversine_km(lat, lon, _offset_north(lat, 149), lon) * 1000
    assert 148.5 < d < 149.5
    assert db.find_nearest_station(conn, _offset_north(lat, 149), lon)["id"] == station
    assert db.find_nearest_station(conn, _offset_north(lat, 400), lon, max_m=500)["id"] == station


def test_find_nearest_station_picks_closest(conn, station):
    far = db.upsert_station(conn, "node/2", "B", "Viada", None, None,
                            _offset_north(54.7, 100), 25.3)
    near = db.upsert_station(conn, "node/3", "C", "Orlen", None, None,
                             _offset_north(54.7, 30), 25.3)
    q = _offset_north(54.7, 60)
    assert db.find_nearest_station(conn, q, 25.3)["id"] == near
    assert far != near


def test_find_nearest_station_east_west(conn, station):
    # 150 m į rytus: lon skirtumas priklauso nuo platumos (cos)
    import math
    dlon = 140 / (111_195.0 * math.cos(math.radians(54.7)))
    assert db.find_nearest_station(conn, 54.7, 25.3 + dlon)["id"] == station
    dlon = 160 / (111_195.0 * math.cos(math.radians(54.7)))
    assert db.find_nearest_station(conn, 54.7, 25.3 + dlon) is None


def test_haversine_known_distance():
    # Vilnius – Kaunas ≈ 92 km
    assert 90 < db.haversine_km(54.6872, 25.2797, 54.8985, 23.9036) < 95


# ---------------------------------------------------------------- jokio DELETE
def test_failed_sync_does_not_delete(conn, station, monkeypatch):
    db.upsert_price(conn, station, "95", 1.599, None, "ena")
    conn.commit()

    def boom(url, **kw):
        raise http_util.HttpError("ReadTimeout", None, url)

    monkeypatch.setattr(http_util, "_sleep", lambda s: None)
    monkeypatch.setattr(http_util, "fetch_json", boom)
    st = osm_stations.sync_osm_stations(conn, bbox=(54.6, 25.2, 54.8, 25.4), region="vilnius")
    assert st["status"] == "error"
    assert _count(conn, "stations") == 1
    assert _count(conn, "current_prices") == 1 and _count(conn, "price_history") == 1


def test_sync_with_fewer_stations_does_not_delete(conn, station, monkeypatch):
    """Overpass grąžina mažiau degalinių nei DB – senos neištrinamos."""
    db.upsert_station(conn, "node/2", "Old", "Viada", None, None, 54.75, 25.35)
    conn.commit()
    monkeypatch.setattr(http_util, "fetch_json", lambda url, **kw: {"elements": [
        {"type": "node", "id": 3, "lat": 54.71, "lon": 25.31,
         "tags": {"amenity": "fuel", "brand": "Orlen"}}]})
    st = osm_stations.sync_osm_stations(conn, bbox=(54.6, 25.2, 54.8, 25.4))
    assert st["status"] == "ok"
    assert {r[0] for r in conn.execute("SELECT osm_id FROM stations")} == {
        "node/1", "node/2", "node/3"}


def test_no_delete_statements_in_production_code():
    """Statinė patikra: surinkėjai ir DB sluoksnis neturi DELETE/DROP/TRUNCATE."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent / "backend"
    offenders = []
    for p in [root / "database.py", *sorted((root / "scrapers").glob("*.py"))]:
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"\b(DELETE\s+FROM|DROP\s+TABLE|TRUNCATE)\b", text, re.I):
            offenders.append(f"{p.name}: {m.group(0)}")
    assert offenders == []


# ---------------------------------------------------------------- geocode / sync_log
def test_geocode_cache_normalized_upsert(conn):
    db.set_geocode_cache(conn, "  Vilnius  Gedimino ", 54.68, 25.28, "A")
    db.set_geocode_cache(conn, "vilnius gedimino", 54.69, 25.29, "B")
    assert _count(conn, "geocode_cache") == 1
    row = db.get_geocode_cache(conn, "VILNIUS   gedimino")
    assert row["display_name"] == "B" and row["lat"] == 54.69


def test_log_sync_validates_status(conn):
    with pytest.raises(ValueError):
        db.log_sync(conn, "osm", None, db.utcnow_iso(), "weird")
    sid = db.log_sync(conn, "osm", "vilnius", db.utcnow_iso(), "partial", 3, 4, "x" * 5000)
    row = conn.execute("SELECT * FROM sync_log WHERE id=?", (sid,)).fetchone()
    assert row["status"] == "partial" and len(row["message"]) == 2000


# ---------------------------------------------------------------- audito pataisos V1/V4/S4
def test_changed_with_older_source_time_is_stale(conn, station, clock):
    assert db.upsert_price(conn, station, "95", 1.599, "2026-12-16T08:00:00Z", "ena") == "new"
    assert db.upsert_price(conn, station, "95", 1.499, "2026-12-15T08:00:00Z", "waze") == "stale"
    r = _price_row(conn, station, "95")
    assert (r["price"], r["prev_price"], r["source"]) == (1.599, None, "ena")
    assert _count(conn, "price_history") == 1


def test_unchanged_updates_source(conn, station):
    db.upsert_price(conn, station, "D", 1.5, None, "ena")
    db.upsert_price(conn, station, "D", 1.5, None, "waze")
    assert _price_row(conn, station, "D")["source"] == "waze"


def test_source_time_sanity(conn, station, clock):
    db.upsert_price(conn, station, "95", 1.5, "2030-01-01T00:00:00Z", "t")
    assert _price_row(conn, station, "95")["updated_at_source"].startswith("2026-12-16T08:")
    db.upsert_price(conn, station, "D", 1.5, "1970-01-01T00:00:00Z", "t")
    assert _price_row(conn, station, "D")["updated_at_source"] is None
    db.upsert_price(conn, station, "LPG", 0.9, "not-a-date", "t")
    assert _price_row(conn, station, "LPG")["updated_at_source"] is None
    with pytest.raises(ValueError):
        db.upsert_price(conn, station, "98", True, None, "t")


def test_set_station_waze_id_does_not_overwrite(conn, station):
    assert db.set_station_waze_id(conn, station, "w1")
    assert not db.set_station_waze_id(conn, station, "w2")
    assert conn.execute("SELECT waze_id FROM stations WHERE id=?", (station,)).fetchone()[0] == "w1"


def test_safe_log_sync_swallows_db_errors(conn):
    conn.execute("DROP TABLE sync_log")
    assert db.safe_log_sync(conn, "osm", "LT", db.utcnow_iso(), "ok") is None
