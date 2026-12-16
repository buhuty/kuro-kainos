"""6 etapas: kasdienė LT statistika (`daily_stats`), `maintenance.prune_old_history`,
`run_all.sync_all` integracija, `GET /api/stats/daily` ir `stats.json` eksportas / seed.

Be realaus tinklo: seed URL (`http_util.fetch_json`) ir kainų šaltiniai mock'inami.
"""
from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import database as db
from backend import export_static as ex
from backend import maintenance
from backend import main
from backend.scrapers import http_util, run_all

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)   # Vilniuje 14:00, 2026-12-16
TODAY = "2026-12-16"


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(base: datetime = NOW, **kw) -> str:
    return iso(base - timedelta(**kw))


def _no_const(name):
    raise ValueError(f"neleistina JSON konstanta {name}")


def strict_json(text: str):
    return json.loads(text, parse_constant=_no_const)


def new_conn(path) -> "db.sqlite3.Connection":
    c = db.get_connection(str(path))
    db.init_db(c)
    ex.prices_q.register_sql_functions(c)
    return c


def add_station(conn, key, name, brand, city, lat=54.68, lon=25.28):
    sid = db.upsert_station(conn, key, name, brand, "Testo g. 1", city, lat, lon)
    conn.commit()
    return sid


def set_price(conn, sid, fuel, price, updated):
    conn.execute(
        "INSERT INTO current_prices (station_id, fuel, price, updated_at_source, checked_at, source) "
        "VALUES (?, ?, ?, ?, ?, 'ena') ON CONFLICT(station_id, fuel) DO UPDATE SET "
        "price = excluded.price, updated_at_source = excluded.updated_at_source",
        (sid, fuel, price, updated, updated or iso(NOW)))
    conn.commit()


def add_hist(conn, sid, fuel, price, when):
    cur = conn.execute("INSERT INTO price_history (station_id, fuel, price, recorded_at, source) "
                       "VALUES (?, ?, ?, ?, 'ena')", (sid, fuel, price, when))
    conn.commit()
    return cur.lastrowid


def add_day(conn, day, fuel="D", lo=1.5, hi=1.7, avg=1.6, med=1.6, n=10,
            lo_s="Pigi", lo_c="Vilnius", hi_s="Brangi", hi_c="Kaunas"):
    conn.execute(
        "INSERT INTO daily_stats (date, fuel, min_price, max_price, avg_price, median_price, "
        "min_station_name, min_city, max_station_name, max_city, station_count, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (day, fuel, lo, hi, avg, med, lo_s, lo_c, hi_s, hi_c, n, day + "T10:00:00Z"))
    conn.commit()


def rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def daily(conn, fuel="D"):
    return rows(conn, "SELECT * FROM daily_stats WHERE fuel = ? ORDER BY date", fuel)


@pytest.fixture
def conn(tmp_path):
    c = new_conn(tmp_path / "t.db")
    yield c
    c.close()


# ==========================================================================
# 1. local_date_str – Europe/Vilnius kalendorinė diena
# ==========================================================================
@pytest.mark.parametrize("utc, expected", [
    # žiema (UTC+2): vidurnaktis Vilniuje = 22:00 UTC
    ("2026-12-15T21:59:59Z", "2026-12-15"),
    ("2026-12-15T22:00:00Z", "2026-12-16"),
    ("2026-12-16T00:30:00Z", "2026-12-16"),
    # vasara (UTC+3): vidurnaktis Vilniuje = 21:00 UTC
    ("2026-06-30T20:59:59Z", "2026-06-30"),
    ("2026-06-30T21:00:00Z", "2026-07-01"),
    # Naujieji metai
    ("2026-12-31T21:59:59Z", "2026-12-31"),
    ("2026-12-31T22:00:00Z", "2027-01-01"),
    # DST perėjimas (2026-03-29 01:00 UTC)
    ("2026-03-28T21:59:59Z", "2026-03-28"),
    ("2026-03-28T22:00:00Z", "2026-03-29"),
    ("2026-03-29T20:59:59Z", "2026-03-29"),
    ("2026-03-29T21:00:00Z", "2026-03-30"),
])
def test_local_date_str_vilnius_midnight(utc, expected):
    dt = datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert db.local_date_str(dt) == expected


def test_local_date_str_naive_is_utc_and_other_tz():
    assert db.local_date_str(datetime(2026, 12, 15, 22, 0, 0)) == "2026-12-16"  # naive = UTC
    tz_ny = timezone(timedelta(hours=-5))
    # 2026-12-15 17:00 -05:00 = 22:00 UTC = 00:00 Vilniuje
    assert db.local_date_str(datetime(2026, 12, 15, 17, 0, 0, tzinfo=tz_ny)) == "2026-12-16"


def test_local_date_str_default_now_format():
    s = db.local_date_str()
    assert len(s) == 10 and datetime.strptime(s, "%Y-%m-%d")


# ==========================================================================
# 2. compute_daily_snapshot / record_daily_stats
# ==========================================================================
@pytest.fixture
def lt(conn):
    """4 degalinės: A Vilnius, B Kaunas, C Šiauliai, S – pasenusi (Klaipėda)."""
    ids = {
        "A": add_station(conn, "node/1", "Neste Žirmūnai", "Neste", "Vilnius"),
        "B": add_station(conn, "node/2", "Viada Savanorių", "Viada", "Kaunas"),
        "C": add_station(conn, "node/3", "Jozita", None, "Šiauliai"),
        "S": add_station(conn, "node/4", "Sena", "Sena", "Klaipėda"),
    }
    set_price(conn, ids["A"], "D", 1.509, ago(hours=2))
    set_price(conn, ids["B"], "D", 1.709, ago(hours=3))
    set_price(conn, ids["C"], "D", 1.609, ago(days=1))
    set_price(conn, ids["S"], "D", 1.199, ago(days=5))              # > 3 d. – atmetama
    set_price(conn, ids["A"], "95", 1.659, ago(hours=2))
    return ids


def test_snapshot_values_and_stale_excluded(conn, lt):
    snap = db.compute_daily_snapshot(conn, now=NOW)
    d = snap["D"]
    assert d["date"] == TODAY and d["fuel"] == "D"
    assert d["min_price"] == 1.509 and d["max_price"] == 1.709
    assert d["avg_price"] == round((1.509 + 1.709 + 1.609) / 3, 3)
    assert d["median_price"] == 1.609
    assert d["station_count"] == 3                 # pasenusi S (1.199) neįskaičiuota
    assert d["min_station_id"] == lt["A"] and d["min_station_name"] == "Neste" and d["min_city"] == "Vilnius"
    assert d["max_station_id"] == lt["B"] and d["max_station_name"] == "Viada" and d["max_city"] == "Kaunas"
    assert d["updated_at"] == iso(NOW)
    assert set(snap) == {"D", "95"}                # 98 / LPG – nėra kainų
    assert snap["95"]["min_price"] == snap["95"]["max_price"] == 1.659
    assert snap["95"]["station_count"] == 1


def test_snapshot_exactly_3_days_included_null_time_and_bad_price_excluded(conn, lt):
    s = add_station(conn, "node/5", "Riba", None, "Alytus")
    n = add_station(conn, "node/6", "Be laiko", None, "Alytus")
    big = add_station(conn, "node/7", "Klaidinga", None, "Alytus")
    set_price(conn, s, "D", 1.409, ago(days=3))          # lygiai 3 d. – įtraukiama (>=)
    old = add_station(conn, "node/8", "Per sena", None, "Alytus")
    set_price(conn, old, "D", 1.009, ago(days=3, seconds=1))  # 3 d. + 1 s – atmetama
    set_price(conn, n, "D", 1.001, None)                 # be šaltinio laiko – atmetama
    set_price(conn, big, "D", 12.5, ago(hours=1))        # >= 10 € – atmetama
    d = db.compute_daily_snapshot(conn, now=NOW)["D"]
    assert d["min_price"] == 1.409 and d["min_station_id"] == s
    assert d["max_price"] == 1.709 and d["station_count"] == 4


def test_snapshot_stats_price_bounds_0_05_and_9_excluded(conn, lt):
    """Statistikoje kainos tik STATS_MIN_PRICE..STATS_MAX_PRICE (0.3–5.0): 0.05 ir 9.0 neįtraukiamos."""
    lo = add_station(conn, "node/21", "Per pigi", None, "Kaunas")
    hi = add_station(conn, "node/22", "Per brangi", None, "Kaunas")
    set_price(conn, lo, "D", 0.05, ago(hours=1))
    set_price(conn, hi, "D", 9.0, ago(hours=1))
    d = db.compute_daily_snapshot(conn, now=NOW)["D"]
    assert d["min_price"] == 1.509 and d["max_price"] == 1.709
    assert d["station_count"] == 3 and d["min_station_id"] == lt["A"] and d["max_station_id"] == lt["B"]
    assert db.STATS_MIN_PRICE == 0.3 and db.STATS_MAX_PRICE == 5.0


def test_snapshot_median_even_and_name_fallback(conn):
    a = add_station(conn, "node/1", "  ", "  ", None)   # tuščias brand/name -> „Degalinė“
    b = add_station(conn, "node/2", "Vardas", None, "  ")
    set_price(conn, a, "LPG", 0.80, ago(hours=1))
    set_price(conn, b, "LPG", 0.90, ago(hours=1))
    d = db.compute_daily_snapshot(conn, now=NOW)["LPG"]
    assert d["median_price"] == 0.85
    assert d["min_station_name"] == "Degalinė" and d["min_city"] is None
    assert d["max_station_name"] == "Vardas" and d["max_city"] is None


def test_record_empty_db_writes_nothing(conn):
    assert db.record_daily_stats(conn, now=NOW) == {}
    assert conn.execute("SELECT COUNT(*) FROM daily_stats").fetchone()[0] == 0


def test_record_daily_stats_row_written(conn, lt):
    snap = db.record_daily_stats(conn, now=NOW)
    assert set(snap) == {"D", "95"}
    (r,) = daily(conn)
    assert r["date"] == TODAY and r["min_price"] == 1.509 and r["max_price"] == 1.709
    assert r["min_station_id"] == lt["A"] and r["max_station_id"] == lt["B"]
    assert r["station_count"] == 3 and r["updated_at"] == iso(NOW)


def test_record_multiple_syncs_keep_day_min_max_and_stations(conn, lt):
    t1 = NOW.replace(hour=6)
    db.record_daily_stats(conn, now=t1)
    # 2 sync: A pabrango (min jau ne A), B atpigo, atsirado pigesnė D degalinė
    d_id = add_station(conn, "node/9", "Pigiausia", "Baltic Petroleum", "Panevėžys")
    set_price(conn, lt["A"], "D", 1.559, iso(NOW.replace(hour=9)))
    set_price(conn, lt["B"], "D", 1.659, iso(NOW.replace(hour=9)))
    set_price(conn, d_id, "D", 1.459, iso(NOW.replace(hour=9)))
    t2 = NOW.replace(hour=10)
    db.record_daily_stats(conn, now=t2)
    (r,) = daily(conn)
    assert r["min_price"] == 1.459 and r["min_station_id"] == d_id
    assert r["min_station_name"] == "Baltic Petroleum" and r["min_city"] == "Panevėžys"
    # dienos maksimumas – iš 1 sync (B 1.709), nors dabar B pigesnė
    assert r["max_price"] == 1.709 and r["max_station_id"] == lt["B"] and r["max_city"] == "Kaunas"
    # avg/median/count – paskutinio sync
    assert r["avg_price"] == round((1.459 + 1.559 + 1.659 + 1.609) / 4, 3)
    assert r["station_count"] == 4 and r["updated_at"] == iso(t2)
    # 3 sync: nauja brangiausia -> max ir max_station atnaujinami, min lieka
    e_id = add_station(conn, "node/10", "Brangi", "Circle K", "Utena")
    set_price(conn, e_id, "D", 1.899, iso(NOW.replace(hour=11)))
    db.record_daily_stats(conn, now=NOW.replace(hour=12))
    (r,) = daily(conn)
    assert r["max_price"] == 1.899 and r["max_station_id"] == e_id and r["max_station_name"] == "Circle K"
    assert r["min_price"] == 1.459 and r["min_station_id"] == d_id


def test_record_equal_min_keeps_first_station(conn, lt):
    db.record_daily_stats(conn, now=NOW.replace(hour=6))
    other = add_station(conn, "node/11", "Kita", "Kita", "Alytus")
    set_price(conn, lt["A"], "D", 1.600, iso(NOW.replace(hour=9)))
    set_price(conn, other, "D", 1.509, iso(NOW.replace(hour=9)))     # tokia pati kaina kaip min
    db.record_daily_stats(conn, now=NOW.replace(hour=10))
    (r,) = daily(conn)
    assert r["min_price"] == 1.509 and r["min_station_id"] == lt["A"]


def test_record_new_day_after_vilnius_midnight(conn, lt):
    """21:30 UTC – dar gruodžio 16 d.; 22:30 UTC – jau 17 d. (nauja eilutė)."""
    late = datetime(2026, 12, 16, 21, 30, tzinfo=timezone.utc)
    after = datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc)
    db.record_daily_stats(conn, now=late)
    set_price(conn, lt["A"], "D", 1.999, iso(after - timedelta(minutes=5)))
    db.record_daily_stats(conn, now=after)
    r = daily(conn)
    assert [x["date"] for x in r] == ["2026-12-16", "2026-12-17"]
    assert r[0]["min_price"] == 1.509        # vakarykštė diena nepakeista
    assert r[1]["min_price"] == 1.609 and r[1]["max_price"] == 1.999


def test_record_all_stale_next_day_no_row(conn, lt):
    later = NOW + timedelta(days=5)
    assert db.record_daily_stats(conn, now=later) == {}
    assert conn.execute("SELECT COUNT(*) FROM daily_stats").fetchone()[0] == 0


def test_record_commit_false_can_rollback(conn, lt):
    db.record_daily_stats(conn, now=NOW, commit=False)
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM daily_stats").fetchone()[0] == 0


def test_daily_stats_schema_without_rowid_and_check():
    c = db.get_connection(":memory:")
    db.init_db(c)
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name = 'daily_stats'").fetchone()[0]
    assert "WITHOUT ROWID" in sql
    with pytest.raises(Exception):
        c.execute("INSERT INTO daily_stats (date, fuel, min_price, max_price, avg_price, updated_at) "
                  "VALUES ('2026-12-16', 'X', 1, 1, 1, 'x')")
    with pytest.raises(Exception):
        c.execute("INSERT INTO daily_stats (date, fuel, min_price, max_price, avg_price, updated_at) "
                  "VALUES ('2026-12-16', 'D', 0, 1, 1, 'x')")
    c.close()


# ==========================================================================
# 3. maintenance.prune_old_history
# ==========================================================================
@pytest.fixture
def hist(conn):
    a = add_station(conn, "node/1", "A", "A", "Vilnius")
    b = add_station(conn, "node/2", "B", "B", "Kaunas")
    set_price(conn, a, "D", 1.5, ago(hours=1))
    set_price(conn, b, "D", 1.6, ago(hours=1))
    ids = {
        "aD200": add_hist(conn, a, "D", 1.9, ago(days=200)),
        "aD150": add_hist(conn, a, "D", 1.8, ago(days=150)),
        "aD100": add_hist(conn, a, "D", 1.7, ago(days=100)),   # bazinis (naujausias prieš langą)
        "aD50": add_hist(conn, a, "D", 1.6, ago(days=50)),
        "aD1": add_hist(conn, a, "D", 1.5, ago(days=1)),
        "a95_120": add_hist(conn, a, "95", 1.7, ago(days=120)),
        "a95_110": add_hist(conn, a, "95", 1.6, ago(days=110)),  # bazinis, nors lango viduje nieko
        "bD10": add_hist(conn, b, "D", 1.6, ago(days=10)),
    }
    add_day(conn, "2026-01-01")
    conn.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
                 "VALUES ('ena', 'LT', ?, ?, 'ok')", (ago(days=300), ago(days=300)))
    conn.commit()
    return {"a": a, "b": b, **ids}


def _hist_ids(conn):
    return {r[0] for r in conn.execute("SELECT id FROM price_history")}


def _counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("stations", "current_prices", "daily_stats", "sync_log", "geocode_cache")}


def test_prune_keeps_baseline_per_pair_and_other_tables(conn, hist):
    before = _counts(conn)
    cp_before = rows(conn, "SELECT * FROM current_prices ORDER BY station_id, fuel")
    n = maintenance.prune_old_history(conn, keep_days=90, now=NOW)
    assert n == 3
    assert _hist_ids(conn) == {hist["aD100"], hist["aD50"], hist["aD1"], hist["a95_110"], hist["bD10"]}
    assert _counts(conn) == before
    assert rows(conn, "SELECT * FROM current_prices ORDER BY station_id, fuel") == cp_before
    # idempotentiška
    assert maintenance.prune_old_history(conn, keep_days=90, now=NOW) == 0


def test_prune_default_keep_days_is_90(conn, hist):
    assert maintenance.DEFAULT_HISTORY_KEEP_DAYS == 90
    assert maintenance.prune_old_history(conn, now=NOW) == 3


def test_prune_cutoff_boundary_strict(conn):
    a = add_station(conn, "node/1", "A", "A", "Vilnius")
    cutoff = NOW - timedelta(days=90)
    old = add_hist(conn, a, "D", 1.9, iso(cutoff - timedelta(seconds=2)))
    just_before = add_hist(conn, a, "D", 1.8, iso(cutoff - timedelta(seconds=1)))  # bazinis
    at = add_hist(conn, a, "D", 1.7, iso(cutoff))                                 # ne < cutoff
    assert maintenance.prune_old_history(conn, keep_days=90, now=NOW) == 1
    assert _hist_ids(conn) == {just_before, at}
    assert old not in _hist_ids(conn)


def test_prune_same_timestamp_keeps_highest_id(conn):
    a = add_station(conn, "node/1", "A", "A", "Vilnius")
    t = ago(days=200)
    first = add_hist(conn, a, "LPG", 0.9, t)
    second = add_hist(conn, a, "LPG", 0.8, t)
    assert maintenance.prune_old_history(conn, keep_days=90, now=NOW) == 1
    assert _hist_ids(conn) == {second} and first != second


@pytest.mark.parametrize("bad", [0, 1, 6, -5])
def test_prune_keep_days_too_small_rejected(conn, hist, bad):
    with pytest.raises(ValueError):
        maintenance.prune_old_history(conn, keep_days=bad, now=NOW)
    assert len(_hist_ids(conn)) == 8


def test_prune_keep_days_7_and_large(conn, hist):
    assert maintenance.prune_old_history(conn, keep_days=10000, now=NOW) == 0
    # keep_days=7: aD200..aD50 seni (aD50 – bazinis), bD10 vienintelis -> lieka
    n = maintenance.prune_old_history(conn, keep_days=7, now=NOW)
    assert _hist_ids(conn) == {hist["aD50"], hist["aD1"], hist["a95_110"], hist["bD10"]}
    assert n == 4


def test_prune_naive_now_and_empty_table(conn):
    assert maintenance.prune_old_history(conn, keep_days=90, now=datetime(2026, 12, 16, 12)) == 0


def test_prune_commit_false_rollback(conn, hist):
    assert maintenance.prune_old_history(conn, keep_days=90, now=NOW, commit=False) == 3
    conn.rollback()
    assert len(_hist_ids(conn)) == 8


def test_prune_uses_history_index(conn):
    plan = " ".join(str(tuple(r)) for r in conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM price_history WHERE station_id = 1 AND fuel = 'D' "
        "AND recorded_at < '2026-01-01'"))
    assert "idx_history_station_fuel_time" in plan


# ==========================================================================
# 4. run_all.sync_all – stats/prune tik pilnam LT sync, klaidos nesulaužo
# ==========================================================================
@pytest.fixture
def sync_env(conn, monkeypatch):
    calls = {"record": 0, "prune": [], "source_regions": []}

    def fake_source(c, regions):
        calls["source_regions"].append(regions)
        return {"status": "ok"}

    monkeypatch.setattr(run_all, "osm_needs_refresh", lambda c, now=None: False)
    monkeypatch.setattr(run_all, "PRICE_SOURCES", {"ena": fake_source})
    monkeypatch.delenv("KURO_PRICE_SOURCES", raising=False)
    monkeypatch.delenv("KURO_HISTORY_KEEP_DAYS", raising=False)

    def fake_record(c, *a, **k):
        calls["record"] += 1
        return {"D": {"min_price": 1.5, "avg_price": 1.6, "max_price": 1.7, "station_count": 3}}

    def fake_prune(c, keep_days=90, **k):
        calls["prune"].append(keep_days)
        return 0

    monkeypatch.setattr(db, "record_daily_stats", fake_record)
    monkeypatch.setattr(maintenance, "prune_old_history", fake_prune)
    return calls


def test_sync_all_full_lt_records_stats_and_prunes(conn, sync_env):
    res = run_all.sync_all(conn)
    assert sync_env["record"] == 1 and sync_env["prune"] == [90]
    assert res["daily_stats"] == {"D": {"min": 1.5, "avg": 1.6, "max": 1.7, "n": 3}}
    assert res["prices"]["ena"] == {"status": "ok"}


@pytest.mark.parametrize("regions", [["vilnius"], ("kaunas", "vilnius")])
def test_sync_all_regional_skips_stats_and_prune(conn, sync_env, regions):
    res = run_all.sync_all(conn, regions=regions)
    assert sync_env["record"] == 0 and sync_env["prune"] == []
    assert "daily_stats" not in res
    assert sync_env["source_regions"] == [regions]


@pytest.mark.parametrize("env, expected", [("10", 30), ("30", 30), ("120", 120), ("0", 30)])
def test_sync_all_keep_days_env_min_30(conn, sync_env, monkeypatch, env, expected):
    monkeypatch.setenv("KURO_HISTORY_KEEP_DAYS", env)
    run_all.sync_all(conn)
    assert sync_env["prune"] == [expected]


def test_sync_all_stats_error_does_not_break_and_prune_runs(conn, sync_env, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("stats sugedo")

    monkeypatch.setattr(db, "record_daily_stats", boom)
    caplog.set_level(logging.ERROR)
    res = run_all.sync_all(conn)
    assert res["prices"]["ena"] == {"status": "ok"} and "daily_stats" not in res
    assert sync_env["prune"] == [90]
    assert "daily_stats" in caplog.text and "stats sugedo" in caplog.text


def test_sync_all_prune_error_does_not_break(conn, sync_env, monkeypatch, caplog):
    def boom(*a, **k):
        raise sqlite3_error()

    def sqlite3_error():
        import sqlite3
        return sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(maintenance, "prune_old_history", boom)
    caplog.set_level(logging.ERROR)
    res = run_all.sync_all(conn)
    assert res["daily_stats"]["D"]["n"] == 3
    assert "price_history" in caplog.text and "locked" in caplog.text


def test_sync_all_bad_env_keep_days_logged(conn, sync_env, monkeypatch, caplog):
    monkeypatch.setenv("KURO_HISTORY_KEEP_DAYS", "abc")
    caplog.set_level(logging.WARNING)
    res = run_all.sync_all(conn)
    assert sync_env["prune"] == [90] and "daily_stats" in res   # numatytoji reikšmė, prune vis tiek vyksta
    warns = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("KURO_HISTORY_KEEP_DAYS" in r.getMessage() for r in warns)


def test_sync_all_real_record_and_prune_integration(conn, monkeypatch):
    """Be mock'ų stats/prune: šaltinis įrašo šviežią kainą -> daily_stats eilutė; sena istorija išvaloma."""
    sid = add_station(conn, "node/1", "Neste", "Neste", "Vilnius")
    real_now = datetime.now(timezone.utc)
    old = [add_hist(conn, sid, "D", p, ago(real_now, days=d)) for p, d in ((1.9, 300), (1.8, 200), (1.7, 120))]

    def source(c, regions):
        set_price(c, sid, "D", 1.555, ago(real_now, minutes=5))
        return {"status": "ok"}

    monkeypatch.setattr(run_all, "osm_needs_refresh", lambda c, now=None: False)
    monkeypatch.setattr(run_all, "PRICE_SOURCES", {"ena": source})
    monkeypatch.delenv("KURO_PRICE_SOURCES", raising=False)
    monkeypatch.delenv("KURO_HISTORY_KEEP_DAYS", raising=False)
    res = run_all.sync_all(conn)
    assert res["daily_stats"]["D"] == {"min": 1.555, "avg": 1.555, "max": 1.555, "n": 1}
    (r,) = daily(conn)
    assert r["date"] == db.local_date_str(real_now)
    assert _hist_ids(conn) == {old[2]}       # paliktas tik bazinis įrašas


# ==========================================================================
# 5. GET /api/stats/daily
# ==========================================================================
@pytest.fixture
def api_db(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setenv("KURO_DB_PATH", path)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("KURO_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    c = new_conn(path)
    yield c
    c.close()


@pytest.fixture
def client(api_db):
    with TestClient(main.create_app(), client=("127.0.0.1", 50000)) as c:
        yield c


def get_stats(client, **params):
    r = client.get("/api/stats/daily", params=params)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    return strict_json(r.text)          # jokių NaN / Infinity


def _fill_days(conn, start="2026-12-01", end="2026-12-16", fuel="D"):
    d = datetime.strptime(start, "%Y-%m-%d")
    last = datetime.strptime(end, "%Y-%m-%d")
    i = 0
    while d <= last:
        add_day(conn, d.strftime("%Y-%m-%d"), fuel=fuel, lo=round(1.5 + i * 0.01, 3),
                hi=round(1.8 + i * 0.01, 3), avg=round(1.65 + i * 0.01, 3), med=round(1.64 + i * 0.01, 3))
        d += timedelta(days=1)
        i += 1


def test_api_stats_empty_db(client):
    d = get_stats(client)
    assert d == {"fuel": "D", "days": 30, "count": 0, "enough_data": False, "latest": None,
                 "period": None, "points": [], "generated_at": iso(NOW)}


def test_api_stats_multi_day_days7_vs_days0(client, api_db):
    _fill_days(api_db)
    d7 = get_stats(client, fuel="D", days=7)
    assert [p["date"] for p in d7["points"]] == [f"2026-12-{x}" for x in range(10, 17)]
    assert d7["count"] == 7 and d7["enough_data"] is True and d7["days"] == 7
    assert d7["latest"]["date"] == TODAY and d7["latest"]["min_price"] == 1.65
    assert d7["period"] == {"from": "2026-12-10", "to": TODAY, "min_price": 1.59,
                            "max_price": 1.95, "avg_price": round(sum(1.65 + i * 0.01 for i in range(9, 16)) / 7, 3)}
    p = d7["latest"]
    assert set(p) == {"date", "min_price", "max_price", "avg_price", "median_price", "spread",
                      "min_station", "min_city", "max_station", "max_city", "station_count", "updated_at"}
    assert p["spread"] == 0.3 and p["min_station"] == "Pigi" and p["max_city"] == "Kaunas"
    d0 = get_stats(client, fuel="D", days=0)
    assert d0["count"] == 16 and d0["points"][0]["date"] == "2026-12-01" and d0["days"] == 0
    assert d0["period"]["min_price"] == 1.5 and d0["period"]["max_price"] == 1.95
    d30 = get_stats(client, fuel="D")
    assert d30["count"] == 16                         # visos 16 d. telpa į 30 d. langą
    d1 = get_stats(client, fuel="D", days=1)
    assert [p["date"] for p in d1["points"]] == [TODAY] and d1["enough_data"] is False


def test_api_stats_points_sorted_and_fuel_isolated(client, api_db):
    add_day(api_db, "2026-12-15", fuel="D")
    add_day(api_db, "2026-12-13", fuel="D")
    add_day(api_db, "2026-12-14", fuel="95", lo=1.4, hi=1.5, avg=1.45)
    d = get_stats(client, fuel="D", days=0)
    assert [p["date"] for p in d["points"]] == ["2026-12-13", "2026-12-15"]
    d95 = get_stats(client, fuel="95", days=0)
    assert [p["date"] for p in d95["points"]] == ["2026-12-14"] and d95["latest"]["min_price"] == 1.4


def test_api_stats_live_fallback_is_read_only(client, api_db):
    _fill_days(api_db, end="2026-12-15")
    a = add_station(api_db, "node/1", "Neste", "Neste", "Vilnius")
    b = add_station(api_db, "node/2", "Viada", "Viada", "Kaunas")
    set_price(api_db, a, "D", 1.499, ago(hours=1))
    set_price(api_db, b, "D", 1.699, ago(hours=2))
    before = rows(api_db, "SELECT * FROM daily_stats ORDER BY fuel, date")
    d = get_stats(client, fuel="D", days=7)
    assert [p["date"] for p in d["points"]][-2:] == ["2026-12-15", TODAY]
    assert d["count"] == 7
    live = d["latest"]
    assert live["date"] == TODAY and live["min_price"] == 1.499 and live["max_price"] == 1.699
    assert live["avg_price"] == 1.599 and live["median_price"] == 1.599 and live["spread"] == 0.2
    assert live["min_station"] == "Neste" and live["min_city"] == "Vilnius"
    assert live["max_station"] == "Viada" and live["station_count"] == 2
    assert live["updated_at"] == iso(NOW)
    # tik skaitymui – DB nepakito (nei šiandienos eilutė, nei kitos)
    assert rows(api_db, "SELECT * FROM daily_stats ORDER BY fuel, date") == before
    get_stats(client, fuel="D", days=0)
    assert api_db.execute("SELECT COUNT(*) FROM daily_stats WHERE date = ?", (TODAY,)).fetchone()[0] == 0


def test_api_stats_live_only_empty_history(client, api_db):
    a = add_station(api_db, "node/1", "Neste", "Neste", "Vilnius")
    set_price(api_db, a, "LPG", 0.799, ago(hours=1))
    d = get_stats(client, fuel="LPG", days=30)
    assert d["count"] == 1 and d["enough_data"] is False and d["latest"]["date"] == TODAY
    assert d["period"] == {"from": TODAY, "to": TODAY, "min_price": 0.799, "max_price": 0.799, "avg_price": 0.799}
    assert d["latest"]["spread"] == 0.0


def test_api_stats_no_live_when_today_row_exists(client, api_db):
    add_day(api_db, TODAY, lo=1.40, hi=1.90)
    a = add_station(api_db, "node/1", "Neste", "Neste", "Vilnius")
    set_price(api_db, a, "D", 1.555, ago(hours=1))
    d = get_stats(client, fuel="D")
    assert d["count"] == 1 and d["latest"]["min_price"] == 1.40   # DB eilutė, ne gyvas taškas


def test_api_stats_stale_prices_no_live_point(client, api_db):
    add_day(api_db, "2026-12-10")
    a = add_station(api_db, "node/1", "Neste", "Neste", "Vilnius")
    set_price(api_db, a, "D", 1.555, ago(days=4))
    d = get_stats(client, fuel="D", days=30)
    assert [p["date"] for p in d["points"]] == ["2026-12-10"]
    assert d["latest"]["date"] == "2026-12-10"


def test_api_stats_days_window_uses_vilnius_date(client, api_db, monkeypatch):
    """22:30 UTC gruodžio 15 = 00:30 gruodžio 16 Vilniuje -> days=1 grąžina 16 d."""
    monkeypatch.setattr(main, "_now", lambda: datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc))
    _fill_days(api_db, start="2026-12-14", end="2026-12-16")
    d = get_stats(client, fuel="D", days=1)
    assert [p["date"] for p in d["points"]] == ["2026-12-16"]
    d2 = get_stats(client, fuel="D", days=2)
    assert [p["date"] for p in d2["points"]] == ["2026-12-15", "2026-12-16"]


def test_api_stats_fuel_98(client, api_db):
    assert get_stats(client, fuel="98")["count"] == 0
    add_day(api_db, "2026-12-15", fuel="98", lo=1.79, hi=1.89, avg=1.84, med=None)
    a = add_station(api_db, "node/1", "Neste", "Neste", "Vilnius")
    set_price(api_db, a, "98", 1.809, ago(hours=1))
    d = get_stats(client, fuel="98", days=7)
    assert d["fuel"] == "98" and d["count"] == 2 and d["enough_data"] is True
    assert d["points"][0]["median_price"] is None
    assert d["latest"]["min_price"] == 1.809


def test_api_stats_min_equals_max(client, api_db):
    add_day(api_db, "2026-12-15", lo=1.6, hi=1.6, avg=1.6)
    add_day(api_db, TODAY, lo=1.6, hi=1.6, avg=1.6)
    d = get_stats(client, fuel="D", days=7)
    assert all(p["spread"] == 0.0 for p in d["points"])
    assert d["period"]["min_price"] == d["period"]["max_price"] == 1.6


@pytest.mark.parametrize("params", [{"fuel": "X"}, {"fuel": "d"}, {"fuel": "95;DROP"}, {"days": -1},
                                    {"days": 3651}, {"days": "abc"}, {"days": "1.5"}])
def test_api_stats_invalid_params_422(client, params):
    assert client.get("/api/stats/daily", params=params).status_code == 422


def test_api_stats_days_max_3650_ok(client, api_db):
    add_day(api_db, "2020-01-01")
    assert get_stats(client, days=3650)["count"] == 1


def test_api_stats_corrupt_inf_row_no_nan_in_json(client, api_db):
    """Net jei į DB pateko ne baigtinė reikšmė (CHECK > 0 praleidžia +Inf) – atsakymas
    turi likti galiojantis JSON (be Infinity/NaN) ir ne 500."""
    add_day(api_db, "2026-12-15")
    api_db.execute("INSERT INTO daily_stats (date, fuel, min_price, max_price, avg_price, updated_at) "
                   "VALUES ('2026-12-14', 'D', 1.5, 1e999, 1.6, '2026-12-14T10:00:00Z')")
    api_db.commit()
    r = client.get("/api/stats/daily", params={"fuel": "D", "days": 7})
    assert r.status_code == 200
    d = strict_json(r.text)
    for p in d["points"]:
        assert all(math.isfinite(p[k]) for k in ("min_price", "max_price", "avg_price", "spread"))


# ==========================================================================
# 6. export_static: stats.json eksportas ir seed atkūrimas
# ==========================================================================
@pytest.fixture
def src(tmp_path):
    c = new_conn(tmp_path / "src.db")
    a = add_station(c, "node/100", "Neste Žirmūnai", "Neste", "Vilnius", 54.71, 25.30)
    b = add_station(c, "way/200", "Viada", "Viada", "Kaunas", 54.89, 23.90)
    set_price(c, a, "D", 1.999, ago(hours=5))
    set_price(c, b, "D", 1.949, ago(hours=6))
    set_price(c, a, "95", 1.699, ago(hours=5))
    add_hist(c, a, "D", 1.999, ago(hours=5))
    add_hist(c, b, "D", 1.949, ago(hours=6))
    c.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
              "VALUES ('ena', 'LT', ?, ?, 'ok')", (ago(hours=1), ago(hours=1)))
    c.commit()
    for day, lo in (("2026-12-13", 1.90), ("2026-12-14", 1.91), ("2026-12-15", 1.92)):
        add_day(c, day, lo=lo, hi=2.10, avg=2.0, med=1.99, n=700, lo_s="Žalgiris <b>", lo_c="Šiauliai")
    add_day(c, "2026-12-15", fuel="LPG", lo=0.79, hi=0.99, avg=0.89, med=None, n=500)
    yield c, {"A": a, "B": b}
    c.close()


@pytest.fixture
def exported(src, tmp_path):
    c, ids = src
    out = tmp_path / "out"
    sizes = ex.export(c, str(out), 30, sync_ok=True, now=NOW)
    return out, ids, sizes


def test_export_stats_json_format(exported):
    out, ids, sizes = exported
    assert "stats.json" in sizes and set(os.listdir(out)) == {"latest.json", "history.json", "stats.json"}
    raw = (out / "stats.json").read_text(encoding="utf-8")
    d = strict_json(raw)
    assert ", " not in raw[:200] and "Šiauliai" in raw and "\\u" not in raw
    assert d["schema_version"] == 1 and d["generated_at"] == iso(NOW)
    assert set(d["fuels"]) == {"95", "98", "D", "LPG"}
    assert d["fuels"]["98"] == []
    dd = d["fuels"]["D"]
    assert [x["d"] for x in dd] == ["2026-12-13", "2026-12-14", "2026-12-15", TODAY]
    assert set(dd[0]) == {"d", "min", "max", "avg", "med", "n", "min_s", "min_c", "max_s", "max_c", "u"}
    assert dd[0] == {"d": "2026-12-13", "min": 1.9, "max": 2.1, "avg": 2.0, "med": 1.99, "n": 700,
                     "min_s": "Žalgiris <b>", "min_c": "Šiauliai", "max_s": "Brangi", "max_c": "Kaunas",
                     "u": "2026-12-13T10:00:00Z"}
    # šiandienos eilutė užfiksuota eksporto metu iš šviežių kainų
    t = dd[-1]
    assert t["min"] == 1.949 and t["max"] == 1.999 and t["n"] == 2 and t["min_c"] == "Kaunas"
    assert d["fuels"]["95"][-1]["d"] == TODAY and d["fuels"]["LPG"][0]["med"] is None


def test_export_records_today_once_and_merges(src, tmp_path):
    c, ids = src
    ex.export(c, str(tmp_path / "o1"), 30, sync_ok=True, now=NOW)
    set_price(c, ids["A"], "D", 1.899, ago(hours=1))
    ex.export(c, str(tmp_path / "o2"), 30, sync_ok=True, now=NOW + timedelta(hours=1))
    d = strict_json((tmp_path / "o2" / "stats.json").read_text(encoding="utf-8"))
    today = [x for x in d["fuels"]["D"] if x["d"] == TODAY]
    assert len(today) == 1 and today[0]["min"] == 1.899 and today[0]["max"] == 1.999


def test_export_stats_record_error_does_not_block(src, tmp_path, monkeypatch, caplog):
    c, _ = src

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(db, "record_daily_stats", boom)
    caplog.set_level(logging.WARNING)
    ex.export(c, str(tmp_path / "o"), 30, sync_ok=True, now=NOW)
    d = strict_json((tmp_path / "o" / "stats.json").read_text(encoding="utf-8"))
    assert [x["d"] for x in d["fuels"]["D"]] == ["2026-12-13", "2026-12-14", "2026-12-15"]
    assert "daily_stats" in caplog.text


def test_build_stats_skips_invalid_rows(tmp_path):
    c = new_conn(tmp_path / "b.db")
    add_day(c, "2026-12-14", lo=1500.0, hi=1600.0, avg=1550.0)    # > ex.MAX_PRICE (1000)
    add_day(c, "2026-12-15", lo=1.5, hi=1.7, avg=1.6, med=5000.0)  # med netinkama -> None
    d = ex.build_stats(c, NOW)
    assert [x["d"] for x in d["fuels"]["D"]] == ["2026-12-15"]
    assert d["fuels"]["D"][0]["med"] is None
    ex.dumps(d)  # allow_nan=False – nemeta
    c.close()


@pytest.mark.parametrize("sync_ok", [False, None])
def test_export_without_successful_sync_writes_no_daily_row(src, tmp_path, sync_ok):
    c, _ = src
    before = rows(c, "SELECT * FROM daily_stats ORDER BY fuel, date")
    ex.export(c, str(tmp_path / "ns"), 30, sync_ok=sync_ok, now=NOW)
    assert rows(c, "SELECT * FROM daily_stats ORDER BY fuel, date") == before
    assert c.execute("SELECT COUNT(*) FROM daily_stats WHERE date = ?", (TODAY,)).fetchone()[0] == 0
    d = strict_json((tmp_path / "ns" / "stats.json").read_text(encoding="utf-8"))
    assert TODAY not in [x["d"] for x in d["fuels"]["D"]]


# seed testams: sėkmingas sync imituojamas (be tinklo), kad run(sync=True) įrašytų šiandienos eilutę
@pytest.fixture
def ok_sync(monkeypatch):
    monkeypatch.setattr(ex, "_sync", lambda conn: True)


def test_seed_restores_daily_stats_from_directory(exported, tmp_path, ok_sync):
    out, _, _ = exported
    code = ex.run(str(tmp_path / "o2"), str(tmp_path / "fresh.db"), sync=True, seed_from=str(out), min_priced=1)
    assert code == 0
    c = new_conn(tmp_path / "fresh.db")
    r = daily(c)
    assert [x["date"] for x in r] == ["2026-12-13", "2026-12-14", "2026-12-15", TODAY]
    assert r[0]["min_station_name"] == "Žalgiris <b>" and r[0]["min_station_id"] is None
    assert r[0]["station_count"] == 700
    assert [x["date"] for x in daily(c, "LPG")] == ["2026-12-15"]
    c.close()
    # antras seed į tą pačią DB – idempotentiška (INSERT OR IGNORE), naujas stats.json toks pat
    assert ex.run(str(tmp_path / "o3"), str(tmp_path / "fresh.db"), sync=True, seed_from=str(out), min_priced=1) == 0
    c = new_conn(tmp_path / "fresh.db")
    assert len(daily(c)) == 4
    c.close()
    d = strict_json((tmp_path / "o3" / "stats.json").read_text(encoding="utf-8"))
    assert [x["d"] for x in d["fuels"]["D"]][:3] == ["2026-12-13", "2026-12-14", "2026-12-15"]


def test_restore_stats_validation(tmp_path):
    c = new_conn(tmp_path / "r.db")
    good = {"d": "2026-12-10", "min": 1.5, "max": 1.7, "avg": 1.6, "med": 1.6, "n": 5,
            "min_s": "  A‮  ", "min_c": "Vilnius", "max_s": "B" * 500, "max_c": None,
            "u": "2026-12-10T10:00:00Z"}
    doc = {"schema_version": 1, "fuels": {
        "D": [
            good,
            dict(good, d="2026-12-17"),                       # ateitis (Vilniuje dar 16 d.)
            dict(good, d="2026-02-30"),                       # neegzistuojanti data
            dict(good, d="2019-12-31"),                       # < 2020
            dict(good, d="2026-12-1"),                        # blogas formatas
            dict(good, d=20261210),
            dict(good, d="2026-12-11", min=1.8, max=1.7),     # min > max
            dict(good, d="2026-12-12", min=float("nan")),
            dict(good, d="2026-12-13", max=float("inf")),
            dict(good, d="2026-12-14", avg="1.6"),
            dict(good, d="2026-12-15", min=True),
            dict(good, d="2026-12-06", avg=1.8),              # avg už min..max ribų
            dict(good, d="2026-12-05", avg=1.4),              # avg žemiau min
            dict(good, d="2026-12-04", med=1.9),              # med už min..max ribų
            dict(good, d="2026-12-03", med=1.4),              # med žemiau min
            dict(good, d="2026-12-09", n=True, med=-1, u="2099-01-01T00:00:00Z"),
            "ne objektas", None, 5,
        ],
        "X": [dict(good, d="2026-12-08")],                    # nežinoma kuro rūšis
        "95": "ne sąrašas",
        "LPG": [dict(good, d=TODAY, min=0.8, max=0.8, avg=0.8, med=0.8)],   # min == max – leistina
    }}
    added = ex.restore_stats(c, doc, now=NOW)
    assert added == 3
    r = {x["date"]: x for x in daily(c)}
    assert set(r) == {"2026-12-10", "2026-12-09"}
    assert r["2026-12-10"]["max_station_name"] == "B" * 120
    assert r["2026-12-09"]["station_count"] == 0 and r["2026-12-09"]["median_price"] is None
    assert r["2026-12-09"]["updated_at"] != "2099-01-01T00:00:00Z"
    assert [x["date"] for x in daily(c, "LPG")] == [TODAY]
    assert ex.restore_stats(c, doc, now=NOW) == 0                 # idempotentiška
    assert ex.restore_stats(c, None) == 0 and ex.restore_stats(c, {"fuels": []}) == 0
    c.close()


def _url_fetch(out, stats_behavior):
    files = {n: strict_json((out / n).read_text(encoding="utf-8")) for n in ("latest.json", "history.json", "stats.json")}
    seen = []

    def fetch(url, **kw):
        name = url.rsplit("/", 1)[1]
        seen.append(name)
        if name == "stats.json":
            if isinstance(stats_behavior, Exception):
                raise stats_behavior
            if stats_behavior is not None:
                return stats_behavior
        return files[name]

    return fetch, seen


def test_seed_url_stats_ok(exported, tmp_path, monkeypatch, ok_sync):
    out, _, _ = exported
    fetch, seen = _url_fetch(out, None)
    monkeypatch.setattr(http_util, "fetch_json", fetch)
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), sync=True, seed_from="https://user.github.io/ks/data/",
                  min_priced=1)
    assert code == 0 and "stats.json" in seen
    c = new_conn(tmp_path / "x.db")
    assert len(daily(c)) == 4
    c.close()


def test_seed_url_stats_404_clean_stats_start(exported, tmp_path, monkeypatch, caplog):
    out, _, _ = exported
    fetch, _ = _url_fetch(out, http_util.HttpError("HTTP 404", 404))
    monkeypatch.setattr(http_util, "fetch_json", fetch)
    caplog.set_level(logging.WARNING)
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from="https://user.github.io/ks/data",
                  min_priced=1)
    assert code == 0
    assert "stats.json nerastas" in caplog.text
    latest = strict_json((tmp_path / "o" / "latest.json").read_text(encoding="utf-8"))
    assert latest["seed_ok"] is True and latest["history_restored"] is True
    c = new_conn(tmp_path / "x.db")
    # seni stats neatkurti, bet šiandiena užfiksuota iš atkurtų šviežių kainų
    assert [x["date"] for x in daily(c)] == [db.local_date_str()] or daily(c) == []
    c.close()
    stats = strict_json((tmp_path / "o" / "stats.json").read_text(encoding="utf-8"))
    assert "2026-12-13" not in [x["d"] for x in stats["fuels"]["D"]]


def test_seed_directory_stats_missing_is_clean_start(exported, tmp_path):
    out, _, _ = exported
    seed = tmp_path / "seed"
    seed.mkdir()
    for n in ("latest.json", "history.json"):
        (seed / n).write_bytes((out / n).read_bytes())
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed), min_priced=1) == 0


@pytest.mark.parametrize("err", [http_util.HttpError("HTTP 500", 500), http_util.HttpError("HTTP 503", 503),
                                 http_util.HttpError("ReadTimeout", None),
                                 http_util.HttpError("Netinkamas JSON", 200),
                                 http_util.HttpError("HTTP 403", 403)])
def test_seed_url_stats_error_exit_4(exported, tmp_path, monkeypatch, caplog, err):
    out, _, _ = exported
    fetch, _ = _url_fetch(out, err)
    monkeypatch.setattr(http_util, "fetch_json", fetch)
    monkeypatch.setattr(run_all, "sync_all", lambda *a, **k: pytest.fail("sync neturėjo vykti"))
    caplog.set_level(logging.ERROR)
    o = tmp_path / "o"
    code = ex.run(str(o), str(tmp_path / "x.db"), sync=True, seed_from="https://user.github.io/ks/data",
                  min_priced=0)
    assert code == ex.EXIT_SEED_FAILED == 4
    assert not o.exists()
    assert "Seed nepavyko" in caplog.text
    c = new_conn(tmp_path / "x.db")
    assert c.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 0   # rollback
    assert c.execute("SELECT COUNT(*) FROM daily_stats").fetchone()[0] == 0
    c.close()


@pytest.mark.parametrize("bad", [
    b"{not json",
    b"\xff\xfe",
    b'{"schema_version": 2, "fuels": {}}',
    b'{"schema_version": 1, "fuels": []}',
    b'{"schema_version": 1}',
    b"[]",
    b'"stats"',
])
def test_seed_directory_corrupt_stats_exit_4(exported, tmp_path, bad):
    out, _, _ = exported
    seed = tmp_path / "seed"
    seed.mkdir()
    for n in ("latest.json", "history.json"):
        (seed / n).write_bytes((out / n).read_bytes())
    (seed / "stats.json").write_bytes(bad)
    o = tmp_path / "o"
    assert ex.run(str(o), str(tmp_path / "x.db"), seed_from=str(seed), min_priced=0) == 4
    assert not o.exists()
    # --allow-clean-start leidžia tęsti
    assert ex.run(str(o), str(tmp_path / "y.db"), seed_from=str(seed), min_priced=0,
                  allow_clean_start=True) == 0
    assert (o / "stats.json").exists()


def test_seed_stats_dir_instead_of_file_exit_4(exported, tmp_path):
    out, _, _ = exported
    seed = tmp_path / "seed"
    seed.mkdir()
    for n in ("latest.json", "history.json"):
        (seed / n).write_bytes((out / n).read_bytes())
    (seed / "stats.json").mkdir()
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed), min_priced=0) == 4


def test_seed_stats_too_large_exit_4(exported, tmp_path, monkeypatch):
    out, _, _ = exported
    seed = tmp_path / "seed"
    seed.mkdir()
    sizes = []
    for n in ("latest.json", "history.json"):
        (seed / n).write_bytes((out / n).read_bytes())
        sizes.append(len((out / n).read_bytes()))
    limit = max(sizes) + 10
    (seed / "stats.json").write_text('{"schema_version": 1, "fuels": {}}' + " " * (limit + 100), encoding="utf-8")
    monkeypatch.setattr(ex, "MAX_SEED_BYTES", limit)
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed), min_priced=0) == 4


def test_cli_seed_from_stats_bad_exit_4(exported, tmp_path):
    out, _, _ = exported
    seed = tmp_path / "seed"
    seed.mkdir()
    for n in ("latest.json", "history.json"):
        (seed / n).write_bytes((out / n).read_bytes())
    (seed / "stats.json").write_text("{", encoding="utf-8")
    assert ex.main(["--out", str(tmp_path / "o"), "--db", str(tmp_path / "x.db"),
                    "--seed-from", str(seed), "--min-priced", "0"]) == 4
