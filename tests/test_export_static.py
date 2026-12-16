"""backend/export_static.py testai (be tinklo; seed URL mock'inamas)."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from backend import database as db
from backend import export_static as ex
from backend import freshness
from backend import main
from backend.scrapers import http_util, run_all

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(**kw):
    return iso(NOW - timedelta(**kw))


def _no_const(name):
    raise ValueError(f"neleistina JSON konstanta {name}")


def strict_load(path):
    with open(path, "rb") as f:
        return json.loads(f.read().decode("utf-8"), parse_constant=_no_const)


def new_conn(path):
    c = db.get_connection(str(path))
    db.init_db(c)
    ex.prices_q.register_sql_functions(c)
    return c


def add_price(conn, sid, fuel, price, updated=None, prev=None, checked=None):
    conn.execute(
        "INSERT INTO current_prices (station_id, fuel, price, prev_price, updated_at_source, "
        "checked_at, source) VALUES (?, ?, ?, ?, ?, ?, 'ena')",
        (sid, fuel, price, prev, updated, checked or iso(NOW)))


def add_hist(conn, sid, fuel, price, when):
    conn.execute("INSERT INTO price_history (station_id, fuel, price, recorded_at, source) "
                 "VALUES (?, ?, ?, ?, 'ena')", (sid, fuel, price, when))


@pytest.fixture
def src(tmp_path):
    """Šaltinio DB: 4 stotys (viena be kainų), istorija su sena dalimi."""
    conn = new_conn(tmp_path / "src.db")
    ids = {
        "A": db.upsert_station(conn, "node/100", "Neste Žirmūnai", "Neste", "Kalvarijų g. 1",
                               "Vilnius", 54.7123456, 25.3012345),
        "B": db.upsert_station(conn, "way/200", "Viada", "Viada", "Savanorių pr. 5",
                               "Kaunas", 54.8985, 23.9036),
        "C": db.upsert_station(conn, "ena/abcdef0123456789", "Jozita", "Jozita", None,
                               "Šiauliai", 55.93, 23.31),
        "E": db.upsert_station(conn, "node/300", "Be kainų", None, None, None, 54.0, 24.0),
    }
    add_price(conn, ids["A"], "D", 1.999, ago(hours=5), prev=2.019)
    add_price(conn, ids["A"], "95", 1.6994, ago(hours=5))
    add_price(conn, ids["B"], "D", 1.949, None)              # be šaltinio laiko
    add_price(conn, ids["C"], "LPG", 0.899, None, prev=float("inf"))  # be laiko, be istorijos
    for p, t in ((2.099, ago(days=45)), (2.059, ago(days=40)), (2.039, ago(days=20)),
                 (2.019, ago(days=3)), (1.999, ago(hours=5))):
        add_hist(conn, ids["A"], "D", p, t)
    add_hist(conn, ids["A"], "D", 1.999, ago(hours=5))     # dublikatas
    add_hist(conn, ids["A"], "95", 1.6994, ago(hours=5))
    add_hist(conn, ids["B"], "D", 1.949, ago(days=2))
    conn.execute("INSERT INTO sync_log (job, region, started_at, finished_at, status) "
                 "VALUES ('osm', 'LT', ?, ?, 'ok'), ('ena', 'LT', ?, ?, 'ok')",
                 (ago(days=2), ago(days=2), ago(hours=1), ago(hours=1)))
    conn.commit()
    yield conn, ids
    conn.close()


@pytest.fixture
def exported(src, tmp_path):
    conn, ids = src
    out = tmp_path / "out"
    sizes = ex.export(conn, str(out), 30, now=NOW)
    return out, ids, sizes


# --------------------------------------------------------------------------
# Eksportas ir formatas
# --------------------------------------------------------------------------
def test_export_writes_both_files_compact(exported):
    out, ids, sizes = exported
    assert set(os.listdir(out)) == {"latest.json", "history.json", "stats.json"}  # be tmp likučių
    raw = (out / "latest.json").read_text(encoding="utf-8")
    assert ", " not in raw[:200] and '": ' not in raw  # separators=(",", ":")
    assert "Žirmūnai" in raw and "\\u" not in raw       # ensure_ascii=False
    assert sizes["latest.json"]["bytes"] == len(raw.encode("utf-8"))
    assert 0 < sizes["latest.json"]["gzip_bytes"] < sizes["latest.json"]["bytes"]


def test_latest_format(exported):
    out, ids, _ = exported
    d = strict_load(out / "latest.json")
    assert d["schema_version"] == 1 and d["generated_at"] == iso(NOW)
    assert d["last_successful_sync"] == ago(hours=1) and d["last_osm_sync"] == ago(days=2)
    assert d["sync_ok"] is True
    assert set(d["attribution"]) == {"stations", "prices"}
    by_id = {s["id"]: s for s in d["stations"]}
    assert len(by_id) == 4
    a = by_id[ids["A"]]
    assert set(a) == {"id", "key", "name", "brand", "address", "city", "lat", "lon", "prices"}
    assert a["key"] == "node/100" and a["lat"] == 54.71235 and a["lon"] == 25.30123
    assert set(a["prices"]) == {"95", "98", "D", "LPG"}
    assert a["prices"]["98"] is None and a["prices"]["LPG"] is None
    assert a["prices"]["D"] == {"price": 1.999, "prev_price": 2.019, "price_diff": -0.02,
                                "updated_at": ago(hours=5)}
    assert a["prices"]["95"]["price"] == 1.699  # 3 skaitmenys
    assert by_id[ids["E"]]["prices"] == {"95": None, "98": None, "D": None, "LPG": None}


def test_updated_at_same_logic_as_api_not_checked_at(exported, src, monkeypatch):
    out, ids, _ = exported
    d = strict_load(out / "latest.json")
    by_id = {s["id"]: s for s in d["stations"]}
    # B: be šaltinio laiko -> paskutinis istorijos įrašas (ne checked_at=NOW)
    assert by_id[ids["B"]]["prices"]["D"]["updated_at"] == ago(days=2)
    # C: nei šaltinio laiko, nei istorijos -> null; inf prev_price -> null
    c = by_id[ids["C"]]["prices"]["LPG"]
    assert c["updated_at"] is None and c["prev_price"] is None and c["price_diff"] is None
    # tas pats kaip API
    conn, _ = src
    api = main._prices_for(conn, [ids["A"], ids["B"], ids["C"]], NOW)
    for sid in (ids["A"], ids["B"], ids["C"]):
        for fuel, p in by_id[sid]["prices"].items():
            if p is None:
                assert api[sid][fuel] is None
            else:
                assert api[sid][fuel]["updated_at"] == p["updated_at"]
                assert api[sid][fuel]["price_diff"] == p["price_diff"]


def test_cities(exported):
    out, _, _ = exported
    cities = {c["name"]: c for c in strict_load(out / "latest.json")["cities"]}
    assert len(cities) >= 60
    assert cities["Vilnius"]["station_count"] == 1 and cities["Šiauliai"]["station_count"] == 1
    assert cities["Klaipėda"]["station_count"] == 0
    assert set(cities["Kaunas"]) == {"name", "lat", "lon", "station_count"}
    assert 54 < cities["Kaunas"]["lat"] < 55


def test_no_nan_and_iso_utc_everywhere(src, tmp_path):
    conn, ids = src
    conn.execute("UPDATE current_prices SET prev_price = ? WHERE fuel = 'D'", (float("-inf"),))
    add_price(conn, ids["E"], "95", float("inf"), ago(hours=1))
    add_hist(conn, ids["E"], "95", float("inf"), ago(hours=1))
    add_hist(conn, ids["E"], "D", 1.5, "blogas-laikas")
    conn.commit()
    ex.export(conn, str(tmp_path / "o"), 30, now=NOW)
    latest = strict_load(tmp_path / "o" / "latest.json")
    history = strict_load(tmp_path / "o" / "history.json")
    assert ISO_RE.match(latest["generated_at"]) and ISO_RE.match(history["generated_at"])
    for s in latest["stations"]:
        for p in s["prices"].values():
            if p is not None:
                assert p["updated_at"] is None or ISO_RE.match(p["updated_at"])
                assert p["prev_price"] is None or p["prev_price"] > 0
    by_id = {s["id"]: s for s in latest["stations"]}
    assert by_id[ids["E"]]["prices"]["95"] is None
    assert str(ids["E"]) not in history["stations"]  # inf ir blogas laikas praleisti
    for fuels in history["stations"].values():
        for pts in fuels.values():
            assert all(ISO_RE.match(t) and isinstance(p, float) for t, p in pts)


def test_history_window_prior_point_and_no_duplicates(exported):
    out, ids, _ = exported
    h = strict_load(out / "history.json")
    assert h["schema_version"] == 1 and h["days"] == 30
    a = h["stations"][str(ids["A"])]
    # 45 d. įrašas nukirptas; 40 d. – paskutinis prieš langą (pradžios taškas)
    assert a["D"] == [[ago(days=40), 2.059], [ago(days=20), 2.039],
                      [ago(days=3), 2.019], [ago(hours=5), 1.999]]
    assert a["95"] == [[ago(hours=5), 1.699]]
    assert h["stations"][str(ids["B"])] == {"D": [[ago(days=2), 1.949]]}
    assert str(ids["C"]) not in h["stations"]


def test_history_days_param(src, tmp_path):
    conn, ids = src
    ex.export(conn, str(tmp_path / "o"), 7, now=NOW)
    h = strict_load(tmp_path / "o" / "history.json")
    assert h["days"] == 7
    assert h["stations"][str(ids["A"])]["D"] == [[ago(days=20), 2.039], [ago(days=3), 2.019],
                                                 [ago(hours=5), 1.999]]


def test_size_realistic_800_stations(tmp_path):
    """800 stočių, 3 kuro rūšys su prev_price, ilgi pavadinimai -> latest.json < 400 KB."""
    conn = new_conn(tmp_path / "big.db")
    for i in range(800):
        sid = db.upsert_station(conn, f"node/{10_000_000_000 + i}", f"Baltic Petroleum {i}",
                                "Baltic Petroleum", f"Savanorių pr. {i}, Panevėžio r. sav.",
                                "Panevėžys", 54.0 + i * 0.0012345, 23.0 + i * 0.0023456)
        for fuel, base in (("95", 1.659), ("D", 1.999), ("LPG", 0.899)):
            add_price(conn, sid, fuel, base + i % 7 / 1000, ago(hours=i % 50),
                      prev=base + 0.02)
            for d in range(0, 30, 3):
                add_hist(conn, sid, fuel, base + d / 1000, ago(days=d, hours=1))
    conn.commit()
    sizes = ex.export(conn, str(tmp_path / "o"), 30, now=NOW)
    assert sizes["latest.json"]["bytes"] < 400 * 1024, sizes
    assert sizes["history.json"]["bytes"] < 2 * 1024 * 1024, sizes
    conn.close()


# --------------------------------------------------------------------------
# Seed
# --------------------------------------------------------------------------
def _seed_into_fresh(tmp_path, seed_dir, name="fresh.db"):
    conn = new_conn(tmp_path / name)
    latest, history = ex.load_seed(str(seed_dir))
    st = ex.apply_seed(conn, latest, history)
    return conn, st


def test_seed_from_directory_restores_ids_prices_history(exported, tmp_path):
    out, ids, _ = exported
    conn, st = _seed_into_fresh(tmp_path, out)
    assert st["stations"] == 4 and st["remapped"] == 0 and st["skipped"] == 0
    rows = {r["osm_id"]: r for r in conn.execute("SELECT * FROM stations")}
    assert rows["node/100"]["id"] == ids["A"] and rows["way/200"]["id"] == ids["B"]
    assert rows["ena/abcdef0123456789"]["source"] == "ena"
    assert rows["node/100"]["source"] == "osm" and rows["node/100"]["name"] == "Neste Žirmūnai"
    cp = conn.execute("SELECT * FROM current_prices WHERE station_id = ? AND fuel = 'D'",
                      (ids["A"],)).fetchone()
    assert cp["price"] == 1.999 and cp["prev_price"] == 2.019
    assert cp["updated_at_source"] == ago(hours=5)
    hist = [tuple(r) for r in conn.execute(
        "SELECT recorded_at, price FROM price_history WHERE station_id = ? AND fuel = 'D' "
        "ORDER BY recorded_at", (ids["A"],))]
    assert hist == [(ago(days=40), 2.059), (ago(days=20), 2.039), (ago(days=3), 2.019),
                    (ago(hours=5), 1.999)]
    # sync laikai atkurti -> OSM nesiunčiamas iš naujo (kas 7 d.)
    assert run_all.osm_needs_refresh(conn, now=NOW) is False
    assert ex.last_successful_sync(conn) == ago(hours=1)
    # pakartotinis eksportas – tie patys duomenys
    ex.export(conn, str(tmp_path / "again"), 30, now=NOW)
    a, b = strict_load(out / "latest.json"), strict_load(tmp_path / "again" / "latest.json")
    assert a["stations"] == b["stations"]
    assert (strict_load(out / "history.json")["stations"]
            == strict_load(tmp_path / "again" / "history.json")["stations"])
    conn.close()


def test_seed_then_new_import_prev_price_and_no_history_dup(exported, tmp_path, monkeypatch):
    """Po seed naujas ENA importas (upsert_price): pakitusi kaina -> prev_price iš seed'o,
    nepakitusi kaina -> istorija nedubliuojama."""
    out, ids, _ = exported
    conn, _ = _seed_into_fresh(tmp_path, out)
    monkeypatch.setattr(db, "utcnow_iso", lambda: iso(NOW))
    n_before = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    assert db.upsert_price(conn, ids["A"], "95", 1.699, ago(hours=5), "ena") == "unchanged"
    assert db.upsert_price(conn, ids["B"], "D", 1.949, ago(hours=1), "ena") == "unchanged"
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == n_before
    assert db.upsert_price(conn, ids["A"], "D", 1.979, ago(minutes=30), "ena") == "changed"
    conn.commit()
    cp = conn.execute("SELECT * FROM current_prices WHERE station_id = ? AND fuel = 'D'",
                      (ids["A"],)).fetchone()
    assert cp["price"] == 1.979 and cp["prev_price"] == 1.999
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == n_before + 1
    # senesnė kaina nei seed'o -> stale (neperrašo)
    assert db.upsert_price(conn, ids["A"], "95", 1.5, ago(days=1), "ena") == "stale"
    ex.export(conn, str(tmp_path / "o2"), 30, now=NOW)
    st = {s["id"]: s for s in strict_load(tmp_path / "o2" / "latest.json")["stations"]}
    assert st[ids["A"]]["prices"]["D"]["price_diff"] == -0.02
    h = strict_load(tmp_path / "o2" / "history.json")["stations"][str(ids["A"])]["D"]
    assert h[-1] == [ago(minutes=30), 1.979] and len(h) == 5
    conn.close()


def test_seed_twice_is_idempotent(exported, tmp_path):
    out, ids, _ = exported
    conn, _ = _seed_into_fresh(tmp_path, out)
    n = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    latest, history = ex.load_seed(str(out))
    st = ex.apply_seed(conn, latest, history)
    assert st["history"] == 0 and st["prices"] == 0
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == n
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 4
    conn.close()


def test_seed_id_conflict_remaps_history(exported, tmp_path):
    out, ids, _ = exported
    conn = new_conn(tmp_path / "busy.db")
    other = db.upsert_station(conn, "node/999", "Kita", None, None, None, 55.0, 24.0)
    conn.commit()
    assert other == ids["A"]  # id užimtas kitos stoties
    latest, history = ex.load_seed(str(out))
    st = ex.apply_seed(conn, latest, history)
    assert st["remapped"] == 1
    new_a = conn.execute("SELECT id FROM stations WHERE osm_id = 'node/100'").fetchone()[0]
    assert new_a != ids["A"]
    n = conn.execute("SELECT COUNT(*) FROM price_history WHERE station_id = ?",
                     (new_a,)).fetchone()[0]
    assert n == 5  # 4 D + 1 95 – istorija nukeliauja su stotimi
    conn.close()


def test_seed_from_url_mocked(exported, tmp_path, monkeypatch):
    out, ids, _ = exported
    calls = []
    files = {name: strict_load(out / name) for name in ("latest.json", "history.json")}

    def fake_fetch(url, timeout=None, retries=None, max_bytes=None, headers=None, **kw):
        calls.append((url, timeout, max_bytes))
        return files[url.rsplit("/", 1)[1]]

    monkeypatch.setattr(http_util, "fetch_json", fake_fetch)
    conn = new_conn(tmp_path / "url.db")
    latest, history = ex.load_seed("https://user.github.io/kuro-sargas/data/")
    st = ex.apply_seed(conn, latest, history)
    assert [c[0] for c in calls] == ["https://user.github.io/kuro-sargas/data/latest.json",
                                     "https://user.github.io/kuro-sargas/data/history.json"]
    assert all(c[1] and c[2] == ex.MAX_SEED_BYTES for c in calls)
    assert st["stations"] == 4 and st["history"] == 6
    calls.clear()
    ex.load_seed("https://user.github.io/kuro-sargas/data/latest.json")
    assert calls[0][0] == "https://user.github.io/kuro-sargas/data/latest.json"
    conn.close()


def test_seed_url_404_is_first_run_clean_start(tmp_path, monkeypatch, caplog):
    """K1: 404 (pirmas paleidimas) -> švarus startas, exit 0."""
    def boom(*a, **kw):
        raise http_util.HttpError("HTTP 404", 404)

    monkeypatch.setattr(http_util, "fetch_json", boom)
    caplog.set_level(logging.WARNING)
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"),
                  seed_from="https://example.invalid/data", min_priced=0)
    assert code == 0
    assert "pirmas paleidimas" in caplog.text
    d = strict_load(tmp_path / "o" / "latest.json")
    assert d["stations"] == [] and d["seed_ok"] is False and d["history_restored"] is False


SEED_ERRORS = [http_util.HttpError("HTTP 503", 503), http_util.HttpError("HTTP 500", 500),
               http_util.HttpError("ReadTimeout", None),
               http_util.HttpError("Netinkamas JSON", 200),
               http_util.HttpError("Per didelis atsakymas", 200),
               http_util.HttpError("HTTP 403", 403)]


@pytest.mark.parametrize("err", SEED_ERRORS)
@pytest.mark.parametrize("failing", ["latest.json", "history.json"])
def test_seed_url_non_404_error_exit_4(exported, tmp_path, monkeypatch, caplog, err, failing):
    """K1: 5xx / timeout / blogas JSON (latest ARBA history) -> exit 4, failai nerašomi,
    sync nepaleidžiamas."""
    out, _, _ = exported
    files = {n: strict_load(out / n) for n in ("latest.json", "history.json")}

    def fetch(url, **kw):
        name = url.rsplit("/", 1)[1]
        if name == failing:
            raise err
        return files[name]

    monkeypatch.setattr(http_util, "fetch_json", fetch)
    monkeypatch.setattr(run_all, "sync_all", lambda *a, **k: pytest.fail("sync neturėjo vykti"))
    caplog.set_level(logging.ERROR)
    o = tmp_path / "o"
    code = ex.run(str(o), str(tmp_path / "x.db"), sync=True,
                  seed_from="https://example.invalid/data", min_priced=0)
    assert code == ex.EXIT_SEED_FAILED == 4
    assert not o.exists()
    assert "Seed nepavyko" in caplog.text and "--allow-clean-start" in caplog.text
    conn = new_conn(tmp_path / "x.db")  # rollback – DB tuščia
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 0
    conn.close()


def test_seed_error_allow_clean_start(tmp_path, monkeypatch, caplog):
    def boom(*a, **kw):
        raise http_util.HttpError("HTTP 503", 503)

    monkeypatch.setattr(http_util, "fetch_json", boom)
    caplog.set_level(logging.WARNING)
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"),
                  seed_from="https://example.invalid/data", min_priced=0,
                  allow_clean_start=True)
    assert code == 0 and "--allow-clean-start" in caplog.text
    d = strict_load(tmp_path / "o" / "latest.json")
    assert d["seed_ok"] is False and d["history_restored"] is False
    # CLI vėliavėlė
    assert ex.main(["--out", str(tmp_path / "o2"), "--db", str(tmp_path / "y.db"),
                    "--seed-from", "https://example.invalid/data", "--min-priced", "0"]) == 4
    assert ex.main(["--out", str(tmp_path / "o2"), "--db", str(tmp_path / "y.db"),
                    "--seed-from", "https://example.invalid/data", "--min-priced", "0",
                    "--allow-clean-start"]) == 0


def test_seed_retries_3(monkeypatch):
    seen = {}

    def fetch(url, retries=None, url_check=None, **kw):
        seen.update(retries=retries, url_check=url_check)
        raise http_util.HttpError("HTTP 404", 404)

    monkeypatch.setattr(http_util, "fetch_json", fetch)
    with pytest.raises(ex.SeedError):
        ex.load_seed("https://example.invalid/data")
    assert seen["retries"] == 3 and seen["url_check"] is ex.seed_url_allowed


def test_seed_ok_fields_in_latest(exported, tmp_path):
    out, _, _ = exported
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(out), min_priced=1)
    d = strict_load(tmp_path / "o" / "latest.json")
    assert code == 0 and d["seed_ok"] is True and d["history_restored"] is True
    ex.run(str(tmp_path / "o3"), str(tmp_path / "x.db"), min_priced=1)  # be seed
    d = strict_load(tmp_path / "o3" / "latest.json")
    assert d["seed_ok"] is None and d["history_restored"] is False


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("seed_dir_exists", [True, False])
def test_seed_directory_missing_file_clean_start(tmp_path, seed_dir_exists):
    seed = tmp_path / "seed"
    if seed_dir_exists:
        seed.mkdir()
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=0)
    assert code == 0
    assert strict_load(tmp_path / "o" / "latest.json")["seed_ok"] is False


@pytest.mark.parametrize("latest", [
    "{blogas json",
    '{"schema_version": 2, "stations": []}',     # kita schema
    '{"schema_version": 1}',                      # nėra stations
    '[1, 2, 3]',
    "\xff\xfe",                                   # ne UTF-8 (įrašoma kaip latin-1)
    "[" * 100000 + "]" * 100000,                  # per gilus -> RecursionError
])
def test_seed_directory_bad_latest_exit_4(tmp_path, latest):
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "latest.json").write_bytes(latest.encode("latin-1") if latest == "\xff\xfe"
                                       else latest.encode("utf-8"))
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=0)
    assert code == 4 and not (tmp_path / "o").exists()
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=0, allow_clean_start=True) == 0


def test_seed_directory_is_dir_not_file_exit_4(tmp_path):
    seed = tmp_path / "seed"
    (seed / "latest.json").mkdir(parents=True)  # egzistuoja, bet ne failas
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=0) == 4


def test_seed_nan_station_skipped_ok(tmp_path):
    seed = tmp_path / "seed"
    _write(seed / "latest.json",
           '{"schema_version": 1, "stations": [{"id": 1, "key": "node/1", "lat": NaN, "lon": 25}]}')
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=0) == 0


def test_seed_bad_history_exit_4_missing_history_ok(exported, tmp_path, caplog):
    out, ids, _ = exported
    seed = tmp_path / "seed"
    _write(seed / "latest.json", (out / "latest.json").read_text(encoding="utf-8"))
    _write(seed / "history.json", '{"schema_version": 99}')
    with pytest.raises(ex.SeedError) as e:
        ex.load_seed(str(seed))
    assert not e.value.not_found
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "h.db"), seed_from=str(seed),
                  min_priced=1) == 4
    # history.json nėra (404 atitikmuo) -> tik kainos, exit 0, history_restored=false
    os.unlink(seed / "history.json")
    caplog.set_level(logging.WARNING)
    latest, history = ex.load_seed(str(seed))
    assert history is None and "history.json nerastas" in caplog.text
    conn = new_conn(tmp_path / "h2.db")
    st = ex.apply_seed(conn, latest, history)
    assert st["stations"] == 4 and st["prices"] == 4 and st["history"] == 0
    conn.close()
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "h3.db"), seed_from=str(seed),
                  min_priced=1) == 0
    d = strict_load(tmp_path / "o" / "latest.json")
    assert d["seed_ok"] is True and d["history_restored"] is False


def test_seed_overflow_values_do_not_crash(tmp_path):
    """V1: didžiulis int (float() -> OverflowError) – reikšmė atmetama, ne exit 1."""
    big = "1" + "0" * 400
    seed = tmp_path / "seed"
    _write(seed / "latest.json",
           '{"schema_version": 1, "stations": ['
           f'{{"id": 1, "key": "node/1", "lat": {big}, "lon": 25}},'
           f'{{"id": 2, "key": "node/2", "lat": 54.5, "lon": 25.1, '
           f'"prices": {{"D": {{"price": 1.9, "prev_price": {big}}}, "95": {{"price": {big}}}}}}}'
           ']}')
    _write(seed / "history.json",
           f'{{"schema_version": 1, "stations": {{"2": {{"D": [["{ago(days=1)}", {big}]]}}}}}}')
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(seed),
                  min_priced=1)
    assert code == 0
    d = strict_load(tmp_path / "o" / "latest.json")
    assert [s["id"] for s in d["stations"]] == [2]
    assert d["stations"][0]["prices"]["D"]["prev_price"] is None
    assert d["stations"][0]["prices"]["95"] is None


def test_seed_unexpected_exception_is_seed_failure(exported, tmp_path, monkeypatch):
    """V1: bet kokia apply_seed klaida (pvz. RecursionError) -> rollback + exit 4, ne 1."""
    out, _, _ = exported

    def boom(*a, **kw):
        raise RecursionError("per gilu")

    monkeypatch.setattr(ex, "_restore_history", boom)
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"), seed_from=str(out),
                  min_priced=0)
    assert code == 4
    conn = new_conn(tmp_path / "x.db")
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 0  # rollback
    conn.close()


def test_seed_future_times_ignored(tmp_path):
    """S6: laikai iš ateities (> now + 1 val.) atmetami."""
    now = freshness.utcnow()
    fut = iso(now + timedelta(days=30))
    near = iso(now + timedelta(minutes=30))  # < 1 val. – leidžiama
    past = iso(now - timedelta(days=1))
    seed = {"schema_version": 1, "generated_at": fut, "last_osm_sync": fut,
            "last_successful_sync": fut, "stations": [
                {"id": 1, "key": "node/1", "lat": 54.5, "lon": 25.1,
                 "prices": {"D": {"price": 1.9, "updated_at": fut},
                            "95": {"price": 1.6, "updated_at": near}}}]}
    history = {"schema_version": 1, "stations": {"1": {"D": [[past, 1.95], [fut, 1.9]]}}}
    conn = new_conn(tmp_path / "f.db")
    st = ex.apply_seed(conn, seed, history)
    assert st["history"] == 1
    assert conn.execute("SELECT COUNT(*) FROM sync_log").fetchone()[0] == 0
    cp = {r["fuel"]: r for r in conn.execute("SELECT * FROM current_prices")}
    assert cp["D"]["updated_at_source"] is None and cp["95"]["updated_at_source"] == near
    assert cp["D"]["checked_at"] != fut
    assert [r[0] for r in conn.execute("SELECT recorded_at FROM price_history")] == [past]
    conn.close()


def test_seed_duplicate_ids_skipped(tmp_path):
    """S7: pasikartojantis id – antra stotis praleidžiama (nesukuria naujo id)."""
    seed = {"schema_version": 1, "stations": [
        {"id": 7, "key": "node/7", "name": "Pirma", "lat": 54.5, "lon": 25.1,
         "prices": {"D": {"price": 1.9}}},
        {"id": 7, "key": "node/8", "name": "Dublikatas", "lat": 54.6, "lon": 25.2,
         "prices": {"D": {"price": 1.5}}},
    ]}
    conn = new_conn(tmp_path / "d.db")
    st = ex.apply_seed(conn, seed, None)
    assert st["stations"] == 1 and st["duplicates"] == 1
    rows = conn.execute("SELECT id, osm_id, name FROM stations").fetchall()
    assert [tuple(r) for r in rows] == [(7, "node/7", "Pirma")]
    conn.close()


@pytest.mark.parametrize("url,ok", [
    ("https://user.github.io/repo/data/latest.json", True),
    ("http://localhost:8000/data/latest.json", True),
    ("http://127.0.0.1/data/latest.json", True),
    ("http://192.168.1.5:8080/latest.json", True),
    ("http://10.0.0.2/latest.json", True),
    ("http://[::1]:8000/latest.json", True),
    ("http://user.github.io/repo/data/latest.json", False),
    ("http://8.8.8.8/latest.json", False),
    ("ftp://example.com/latest.json", False),
    ("file:///etc/passwd", False),
    ("https:///latest.json", False),
    ("http://localhost.evil.com/latest.json", False),
])
def test_seed_url_allowed(url, ok):
    assert ex.seed_url_allowed(url) is ok


def test_seed_http_public_rejected_exit_4(tmp_path, monkeypatch):
    """S8: viešas http:// seed – atmetamas nesiunčiant užklausos."""
    monkeypatch.setattr(http_util, "fetch_json", lambda *a, **k: pytest.fail("neturėjo siųsti"))
    with pytest.raises(ex.SeedError, match="neleistinas seed URL") as e:
        ex.load_seed("http://user.github.io/repo/data")
    assert not e.value.not_found
    assert ex.run(str(tmp_path / "o"), str(tmp_path / "x.db"),
                  seed_from="http://user.github.io/repo/data", min_priced=0) == 4


def test_seed_https_to_http_redirect_rejected():
    """S8: https -> http peradresavimas atmetamas (url_check galutiniam URL)."""
    import httpx

    def handler(req):
        if req.url.scheme == "https":
            return httpx.Response(302, headers={"Location": "http://evil.example/latest.json"})
        return httpx.Response(200, json={"schema_version": 1, "stations": []})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    with pytest.raises(http_util.HttpError, match="Neleistinas galutinis URL") as e:
        http_util.fetch_json("https://user.github.io/latest.json", client=client,
                             url_check=ex.seed_url_allowed, retries=0)
    assert e.value.retryable is False
    # be peradresavimo – OK
    ok = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"a": 1})), follow_redirects=True)
    assert http_util.fetch_json("https://x.test/l.json", client=ok,
                                url_check=ex.seed_url_allowed) == {"a": 1}


# --------------------------------------------------------------------------
# V2: dydžio riba PRIEŠ skaitant
# --------------------------------------------------------------------------
def test_fetch_json_rejects_by_content_length_without_reading():
    import httpx

    read = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            read.append(1)
            yield b"{}"

    def handler(req):
        return httpx.Response(200, headers={"Content-Length": str(10 ** 9)}, stream=Body())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(http_util.HttpError, match="Per didelis") as e:
        http_util.fetch_json("https://x.test/big", client=client, max_bytes=1000)
    assert read == [] and e.value.retryable is False


def test_fetch_json_stream_limit_without_content_length():
    import httpx

    chunks = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(1000):  # 1000 × 1 KB, be Content-Length
                chunks.append(1)
                yield b" " * 1024

    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, stream=Body())))
    with pytest.raises(http_util.HttpError, match="Per didelis"):
        http_util.fetch_json("https://x.test/big", client=client, max_bytes=10 * 1024)
    assert len(chunks) <= 12  # nustojo skaityti netrukus po ribos


def test_fetch_json_deep_json_is_http_error():
    import httpx

    body = b"[" * 100000 + b"]" * 100000
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=body)))
    with pytest.raises(http_util.HttpError, match="Netinkamas JSON"):
        http_util.fetch_json("https://x.test/deep", client=client)


def test_seed_directory_size_limit_reads_max_plus_one(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    _write(seed / "latest.json", '{"schema_version": 1, "stations": []}' + " " * 5000)
    monkeypatch.setattr(ex, "MAX_SEED_BYTES", 100)
    real_open = open
    reads = []

    class Spy:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def read(self, n=-1):
            reads.append(n)
            return self.f.read(n)

    monkeypatch.setattr("builtins.open", lambda p, m="r", *a, **k: Spy(real_open(p, m, *a, **k)))
    with pytest.raises(ex.SeedError, match="per didelis"):
        ex.load_seed(str(seed))
    assert reads == [101]


def test_seed_invalid_entries_skipped(tmp_path):
    seed = {"schema_version": 1, "generated_at": iso(NOW), "stations": [
        {"id": 5, "key": "node/5", "name": "Gera", "lat": 54.1, "lon": 25.1,
         "prices": {"D": {"price": 1.9, "prev_price": "x", "updated_at": "blogas"},
                    "95": {"price": -1}, "LPG": {"price": True}, "E85": {"price": 1}}},
        {"id": True, "key": "node/6", "lat": 54, "lon": 25},
        {"id": 7, "key": "", "lat": 54, "lon": 25},
        {"id": 8, "key": "node/8", "lat": 91, "lon": 25},
        {"id": 9, "key": "node/9", "lat": 54, "lon": "25"},
        "ne objektas",
    ]}
    history = {"schema_version": 1, "stations": {
        "5": {"D": [[ago(days=1), 1.9], ["blogas", 1.8], [ago(days=2)], [ago(days=3), "x"]],
              "X": [[ago(days=1), 1.0]]},
        "abc": {"D": [[ago(days=1), 1.0]]}, "999": {"D": [[ago(days=1), 1.0]]}}}
    conn = new_conn(tmp_path / "v.db")
    st = ex.apply_seed(conn, seed, history)
    assert st["stations"] == 1 and st["skipped"] == 5 and st["prices"] == 1
    assert st["history"] == 1
    cp = conn.execute("SELECT * FROM current_prices").fetchone()
    assert cp["prev_price"] is None and cp["updated_at_source"] is None
    conn.close()


def test_seed_too_large_file(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    _write(seed / "latest.json", '{"schema_version": 1, "stations": []}' + " " * 200)
    monkeypatch.setattr(ex, "MAX_SEED_BYTES", 100)
    with pytest.raises(ex.SeedError, match="per didelis"):
        ex.load_seed(str(seed))


# --------------------------------------------------------------------------
# run(): sync, min-priced apsauga, atominis rašymas, CLI
# --------------------------------------------------------------------------
def _fake_sync(status):
    def sync(conn, regions=None, sources=None):
        if status == "raise":
            raise RuntimeError("ENA nepasiekiamas")
        db.log_sync(conn, "ena", "LT", db.utcnow_iso(), status)
        return {"osm": "skipped (šviežia)", "prices": {"ena": {"status": status}}}
    return sync


def test_min_priced_guard_keeps_old_files(exported, src, tmp_path, monkeypatch, caplog):
    out, _, _ = exported
    before = (out / "latest.json").read_bytes()
    conn, _ = src
    caplog.set_level(logging.ERROR)
    code = ex.run(str(out), str(tmp_path / "src.db"), min_priced=100)
    assert code == ex.EXIT_TOO_LITTLE == 3
    assert "Per mažai" in caplog.text and "3 < 100" in caplog.text
    assert (out / "latest.json").read_bytes() == before
    assert set(os.listdir(out)) == {"latest.json", "history.json", "stats.json"}


def test_min_priced_guard_empty_db_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(run_all, "sync_all", _fake_sync("error"))
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "e.db"), sync=True)
    assert code == 3 and not (tmp_path / "o").exists()


def test_sync_failed_but_seed_ok_exports_with_flag(exported, tmp_path, monkeypatch, caplog):
    out, ids, _ = exported
    for status in ("raise", "error"):
        monkeypatch.setattr(run_all, "sync_all", _fake_sync(status))
        caplog.clear()
        caplog.set_level(logging.WARNING)
        o = tmp_path / f"o_{status}"
        code = ex.run(str(o), str(tmp_path / f"{status}.db"), sync=True,
                      seed_from=str(out), min_priced=3)
        assert code == 0
        d = strict_load(o / "latest.json")
        assert d["sync_ok"] is False and d["last_successful_sync"] == ago(hours=1)
        assert {s["id"] for s in d["stations"]} == set(ids.values())
        assert "Sinchronizacija nepavyko" in caplog.text


def test_sync_ok_sets_flag(exported, tmp_path, monkeypatch):
    out, _, _ = exported
    monkeypatch.setattr(run_all, "sync_all", _fake_sync("ok"))
    monkeypatch.setattr(db, "utcnow_iso", lambda: iso(NOW))  # sync „dabar“ > seed laikas
    code = ex.run(str(tmp_path / "o"), str(tmp_path / "ok.db"), sync=True,
                  seed_from=str(out), min_priced=1)
    assert code == 0
    d = strict_load(tmp_path / "o" / "latest.json")
    assert d["sync_ok"] is True and d["last_successful_sync"] != ago(hours=1)  # naujas sync


def test_no_sync_flag_from_last_attempt(src, tmp_path):
    conn, _ = src
    db.log_sync(conn, "ena", "LT", ago(minutes=5), "error", message="timeout")
    ex.export(conn, str(tmp_path / "o"), 30, now=NOW)
    d = strict_load(tmp_path / "o" / "latest.json")
    assert d["sync_ok"] is False and d["last_successful_sync"] == ago(hours=1)


def test_atomic_write_failure_leaves_old_files(exported, src, monkeypatch):
    out, _, _ = exported
    before = {n: (out / n).read_bytes() for n in ("latest.json", "history.json")}
    real = ex._write_tmp
    calls = []

    def flaky(directory, name, data):
        calls.append(name)
        if len(calls) == 2:
            raise OSError("diskas pilnas")
        return real(directory, name, data)

    monkeypatch.setattr(ex, "_write_tmp", flaky)
    conn, _ = src
    with pytest.raises(OSError):
        ex.export(conn, str(out), 30, now=NOW + timedelta(hours=1))
    assert {n: (out / n).read_bytes() for n in before} == before
    assert set(os.listdir(out)) == {"latest.json", "history.json", "stats.json"}  # tmp išvalyti


def test_cli_main(src, tmp_path, monkeypatch):
    db_file = str(tmp_path / "src.db")
    assert ex.main(["--db", db_file, "--out", str(tmp_path / "cli"), "--min-priced", "1",
                    "--history-days", "7"]) == 0
    assert strict_load(tmp_path / "cli" / "history.json")["days"] == 7
    assert ex.main(["--db", db_file, "--out", str(tmp_path / "cli2")]) == 3  # 3 < 100
    for bad in (["--history-days", "0"], ["--history-days", "x"], ["--min-priced", "-1"]):
        with pytest.raises(SystemExit) as e:
            ex.main(bad)
        assert e.value.code == 2


def test_cli_unexpected_error_exit_1(tmp_path, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("netikėta")

    monkeypatch.setattr(ex, "run", boom)
    assert ex.main(["--out", str(tmp_path / "o")]) == 1


def test_dumps_rejects_nan():
    with pytest.raises(ValueError):
        ex.dumps({"x": float("nan")})
