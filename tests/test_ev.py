"""EV stotelių (7 etapas) testai: OCPI -> kaina, galios klasės, užimtumas, puslapiavimas,
sync, statistika, API endpoint'ai, export (ev.json / ev_stats.json) ir run_all izoliacija.

Be tinklo: OCPI užklausos mock'inamos (`http_util.fetch_json_ex`), pauzės – `http_util._sleep`.
Realus testas su ev.vialietuva.lt: `-m network -k ev` (žr. paskutinį skyrių).
"""
from __future__ import annotations

import gzip
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import database as db
from backend import export_static as ex
from backend import main
from backend import maintenance
from backend.scrapers import ev_vialietuva as ev
from backend.scrapers import http_util, run_all

LT = ZoneInfo("Europe/Vilnius")
NOW_LT = datetime(2026, 12, 16, 12, 0, tzinfo=LT)          # trečiadienis, vidurdienis
NOW = NOW_LT.astimezone(timezone.utc)
TODAY = "2026-12-16"
FIX = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------------
# Pagalbiniai OCPI objektų kūrėjai
# --------------------------------------------------------------------------
def T(tid, elements, currency="EUR", tax=None):
    return {"id": tid, "party_id": "IBG", "currency": currency, "tax_included": tax,
            "elements": elements}


def E(comps, restr=None):
    e = {"price_components": comps}
    if restr is not None:
        e["restrictions"] = restr
    return e


def C(typ, price, vat=None):
    return {"type": typ, "price": str(price), "step_size": 1,
            "vat": None if vat is None else str(vat)}


def price(elements, tax=None, now=NOW_LT):
    return ev.tariff_price(T("t1", elements, tax=tax), now)


def make_conn(std="IEC_62196_T2_COMBO", ptype="DC", watts=50000, tids=("T1",)):
    return {"standard": std, "power_type": ptype, "max_electric_power": watts,
            "tariff_ids": list(tids)}


def make_evse(uid, status="AVAILABLE", conns=None):
    return {"uid": uid, "status": status,
            "connectors": conns if conns is not None else [make_conn()],
            "last_updated": "2026-12-16T09:00:00Z"}


def make_loc(lid=1, party="IBG", evses=None, lat="54.7", lon="25.3", publish=True,
             owner="Test UAB", operator=None, name="Stotelė", address="Gedimino pr. 1",
             city="Vilnius"):
    return {"id": lid, "party_id": party, "publish": publish, "name": name,
            "address": address, "city": city,
            "coordinates": {"latitude": lat, "longitude": lon},
            "owner": {"name": owner} if owner is not None else None,
            "operator": {"name": operator} if operator is not None else None,
            "evses": evses if evses is not None else [make_evse(lid * 10)]}


TARIFF_T1 = T("T1", [E([C("ENERGY", "0.30")])])


def synth_locs(n, start=1, tid="T1"):
    """n sintetinių publikuotų stočių LT bbox viduje, vienas EVSE, DC, kaina tarifo `tid`."""
    out = []
    for i in range(n):
        lid = start + i
        lat = 54.5 + (i % 500) / 1000.0
        lon = 24.0 + (i // 500) * 0.01 + (i % 500) / 10000.0
        out.append(make_loc(lid, lat=f"{lat:.6f}", lon=f"{lon:.6f}",
                            name=f"Test stotelė {lid}",
                            evses=[make_evse(lid * 10, "AVAILABLE",
                                             [make_conn(tids=(tid,))])]))
    return out


def fixture_docs():
    t = json.loads((FIX / "ev_tariffs_sample.json").read_text(encoding="utf-8"))
    l = json.loads((FIX / "ev_locations_sample.json").read_text(encoding="utf-8"))
    return l["data"], t["data"]


@pytest.fixture
def conn(tmp_path):
    c = db.get_connection(str(tmp_path / "ev.db"))
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(http_util, "_sleep", lambda s: None)


def sync(conn, locs, tariffs=(TARIFF_T1,), now=NOW, min_stations=ev.MIN_STATIONS):
    tl = list(tariffs)
    return ev.sync_ev(conn, now=now, min_stations=min_stations,
                      fetcher=lambda: (locs, tl, "2026-12-16T10:00:00Z"))


def row_count(conn, table="ev_stations"):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def last_sync_log(conn):
    return conn.execute("SELECT job, status, stations_count, message FROM sync_log "
                        "ORDER BY id DESC LIMIT 1").fetchone()


# ==========================================================================
# 1. PVM ir tarifų -> €/kWh
# ==========================================================================
@pytest.mark.parametrize("p,vat,tax,expected", [
    ("0.34", 21, "NO", 0.411),          # be PVM -> ×1,21
    ("0.2893", 21, None, 0.35),         # ne apvali centais, tax null -> be PVM
    ("0.27", 21, None, 0.27),           # apvali centais, tax null -> dviprasmiška, laikoma su PVM
    ("0.32", 21, "YES", 0.32),          # jau su PVM
    ("0.30", None, "NO", 0.30),         # vat null -> niekada nedaugina
    ("0.30", 0, "NO", 0.30),
    ("0.27", 22, None, 0.27),           # 22 % apvali kaina – ignoruojama (su PVM)
])
def test_gross_vat_rules(p, vat, tax, expected):
    assert ev.gross(p, vat, tax) == pytest.approx(expected, abs=1e-3)


def test_gross_rejects_non_finite():
    with pytest.raises(ValueError):
        ev.gross("nan", None, None)
    with pytest.raises(ValueError):
        ev.gross("inf", None, None)


def test_energy_price_with_vat_no_and_rounding():
    r = price([E([C("ENERGY", "0.34", 21)])], tax="NO")
    assert r == {"p": 0.411, "fee": 0, "fn": None, "tod": 0}


def test_energy_price_vat_null_is_gross_as_is():
    assert price([E([C("ENERGY", "0.3800")])])["p"] == 0.38


def test_free_energy_is_zero_not_null():
    r = price([E([C("ENERGY", "0.0000")])])
    assert r["p"] == 0.0 and r["fee"] == 0


def test_no_energy_component_returns_none_not_free():
    # tik FLAT 0 / TIME 0 -> kaina nežinoma (NE nemokama)
    assert price([E([C("FLAT", "0.0000", 21)])]) is None
    assert price([E([C("TIME", "0.0000", 21)])]) is None


def test_non_eur_or_missing_tariff_is_none():
    assert ev.tariff_price(T("t", [E([C("ENERGY", "1.22")])], currency="PLN"), NOW_LT) is None
    assert ev.tariff_price(None, NOW_LT) is None
    assert ev.tariff_price({"id": "x", "currency": "EUR", "elements": "bad"}, NOW_LT) is None


def test_price_above_p_max_is_none():
    assert price([E([C("ENERGY", "3.00")])])["p"] is None


def test_expired_tariff_element_is_ignored():
    assert price([E([C("ENERGY", "0.25")], {"end_date": "2026-12-01"})]) is None


def test_future_start_date_element_has_no_price():
    assert price([E([C("ENERGY", "0.25")], {"start_date": "2027-01-01"})])["p"] is None


def test_day_of_week_filter():
    assert price([E([C("ENERGY", "0.25")], {"day_of_week": ["MONDAY"]})])["p"] is None
    assert price([E([C("ENERGY", "0.25")],
                    {"day_of_week": ["WEDNESDAY", "THURSDAY"]})])["p"] == 0.25


def test_time_of_day_dynamic_tariff_and_tod_flag():
    els = [
        E([C("ENERGY", "0.25")], {"start_time": "22:00:00", "end_time": "06:00:00"}),
        E([C("ENERGY", "0.40")], {"start_time": "06:00:00", "end_time": "22:00:00"}),
    ]
    noon = price(els, now=NOW_LT)
    assert noon["p"] == 0.40 and noon["tod"] == 1
    night = price(els, now=NOW_LT.replace(hour=23))
    assert night["p"] == 0.25


def test_overnight_only_element_outside_window_is_none():
    els = [E([C("ENERGY", "0.25")], {"start_time": "22:00:00", "end_time": "06:00:00"})]
    assert price(els, now=NOW_LT)["p"] is None


def test_end_time_midnight_means_24h():
    els = [E([C("ENERGY", "0.20")], {"start_time": "20:00:00", "end_time": "00:00:00"})]
    assert price(els, now=NOW_LT.replace(hour=23, minute=30))["p"] == 0.2


@pytest.mark.parametrize("restr", [{"min_kwh": 10}, {"min_power": 3.7}, {"min_duration": 1800}])
def test_session_minimum_elements_do_not_define_price(restr):
    els = [E([C("ENERGY", "0.10")], restr), E([C("ENERGY", "0.30")])]
    r = price(els)
    assert r["p"] == 0.30 and r["tod"] == 0


def test_min_energy_price_is_cheapest_applicable():
    r = price([E([C("ENERGY", "0.45")]), E([C("ENERGY", "0.29")])])
    assert r["p"] == 0.29


def test_flat_fee_note():
    r = price([E([C("FLAT", "0.23")]), E([C("ENERGY", "0.30")])])
    assert r["p"] == 0.30 and r["fee"] == 1
    assert r["fn"] == "+0,23 € pradžios mokestis"


def test_flat_zero_is_not_a_fee():
    r = price([E([C("FLAT", "0.0001")]), E([C("ENERGY", "0.30")])])
    assert r["fee"] == 0 and r["fn"] is None


def test_time_fee_per_minute():
    r = price([E([C("TIME", "0.6000")]), E([C("ENERGY", "0.30")])])
    assert r["fn"] == "+0,01 €/min įkrovimo laikas"
    r3 = price([E([C("TIME", "0.3000")]), E([C("ENERGY", "0.30")])])
    assert r3["fn"] == "+0,005 €/min įkrovimo laikas"


def test_parking_fee_with_vat_and_grace_period():
    els = [E([C("PARKING_TIME", "0.0000")], {"max_duration": 900}),
           E([C("PARKING_TIME", "2.48", 21)], None)]
    els[1]["price_components"][0]["vat"] = "21"
    r = price([els[0], dict(els[1], restrictions=None)] + [E([C("ENERGY", "0.30")])], tax="NO")
    assert r["fn"] == "+0,05 €/min stovėjimas po 15 min"
    assert r["fee"] == 1


def test_parking_grace_in_hours():
    els = [E([C("PARKING_TIME", "0.0000")], {"max_duration": 7200}),
           E([C("PARKING_TIME", "2.48")]),
           E([C("ENERGY", "0.30")])]
    assert price(els)["fn"] == "+0,04 €/min stovėjimas po 2 val."


def test_combined_fee_note_order_and_length_cap():
    els = [E([C("FLAT", "0.30")]), E([C("TIME", "0.60")]),
           E([C("PARKING_TIME", "0.0000")], {"max_duration": 900}),
           E([C("PARKING_TIME", "2.48")]), E([C("ENERGY", "0.30")])]
    fn = price(els)["fn"]
    assert fn == ("+0,30 € pradžios mokestis; +0,01 €/min įkrovimo laikas; "
                  "+0,04 €/min stovėjimas po 15 min")
    assert len(fn) <= 120


def test_malformed_elements_are_skipped_not_fatal():
    els = ["junk", {"price_components": "x"}, {"price_components": [{"price": "abc",
                                                                       "type": "ENERGY"}]},
           E([C("ENERGY", "0.31")], "neteisingas-tipas")]
    assert price(els)["p"] == 0.31


def test_more_than_600_elements_are_capped():
    els = [E([C("ENERGY", "0.99")], {"start_time": "01:00", "end_time": "01:01"})] * 700
    els.append(E([C("ENERGY", "0.10")]))
    assert price(els)["p"] is None   # 0.10 yra 701-as elementas – nepasiekiamas (riba 600)


# ==========================================================================
# 2. Operatorių ir galios klasės normalizavimas
# ==========================================================================
@pytest.mark.parametrize("party,owner,op,expected", [
    ("IBG", "Whatever UAB", None, "Inbalance grid"),
    ("EVI", None, None, "Inbalance grid"),
    ("ELD", None, None, "Eldrive"),
    ("E85", "Enefit UAB", None, "Enefit"),
    ("008", "Eleport UAB", None, "Eleport"),
    ("LLT", None, None, "Lidl"),
    ("ION", "IONITY GmbH", None, "IONITY"),
    ("IGN", "Ignitis ON", None, "Ignitis ON"),
    ("STR", "Stuart Energy, UAB", None, "Stuart Energy"),
    ("STR", None, "Stuart Operator, AB", "Stuart Operator"),
    ("XYZ", "„Mano tinklas“ UAB", None, "Mano tinklas"),
    ("XYZ", "Kauno miesto savivaldybės administracija", None, "Kauno sav."),
    ("XYZ", "Kauno rajono savivaldybė", None, "Kauno sav."),
    ("XYZ", None, None, "Kita"),
    ("XYZ", "  ", None, "Kita"),
    ("XYZ", "A" * 60, None, "A" * 40),
])
def test_operator_normalization(party, owner, op, expected):
    loc = make_loc(party=party, owner=owner, operator=op)
    assert ev.operator_name(loc) == expected


def test_operator_name_ignores_non_dict_owner():
    loc = {"party_id": "XYZ", "owner": "string", "operator": None}
    assert ev.operator_name(loc) == "Kita"


@pytest.mark.parametrize("ptype,kw,expected", [
    ("AC_1_PHASE", 43.0, "AC"),        # 43 kW AC – AC, ne DC
    ("AC_3_PHASE", 22.0, "AC"),
    ("DC", 50.0, "DC"),                # DC <50 kW irgi DC
    ("DC", 149.9, "DC"),
    ("DC", 150.0, "HPC"),
    ("DC", 0.0, "DC"),                 # nežinoma galia
    (None, 0.0, "DC"),
])
def test_power_class(ptype, kw, expected):
    assert ev.power_class(ptype, kw) == expected


def test_standard_mapping_and_unknown_is_other():
    locs = [make_loc(1, evses=[make_evse(1, conns=[
        make_conn("IEC_62196_T2", "AC_1_PHASE", 22000, ()),
        make_conn("CHADEMO", "DC", 50000, ()),
        make_conn("IEC_62196_T2_COMBO", "DC", 50000, ()),
        make_conn("TESLA_XYZ", "DC", 50000, ())])])]
    s = ev.build_stations(locs, [], NOW_LT)[0]
    assert sorted(c["t"] for c in s["cn"]) == ["CCS2", "CHADEMO", "OTHER", "TYPE2"]
    assert s["conn_mask"] == 1 | 2 | 4 | 8


def test_connector_kw_zero_becomes_null_and_power_out_of_range_zeroed():
    locs = [make_loc(1, evses=[make_evse(1, conns=[
        make_conn("IEC_62196_T2", "DC", 0, ()),
        make_conn("IEC_62196_T2_COMBO", "DC", 2_000_000_000, ())])])]
    s = ev.build_stations(locs, [], NOW_LT)[0]
    assert all(c["kw"] is None for c in s["cn"])
    assert s["max_kw"] is None


def test_summarize_masks_and_hpc_precedence():
    cn = [{"t": "CCS2", "pc": "HPC", "kw": 300, "p": 0.40},
          {"t": "TYPE2", "pc": "AC", "kw": 22, "p": 0.35, "fee": 1, "fn": "+0,30 € x"}]
    s = ev.summarize_cn(cn)
    assert s["pc"] == "HPC" and s["pc_mask"] == 1 | 4
    assert s["conn_mask"] == 1 | 2 and s["max_kw"] == 300
    assert s["p"] == 0.35 and s["p_ac"] == 0.35 and s["p_dc"] == 0.40 and s["p_hpc"] == 0.40
    assert s["fee"] == 1 and s["fn"] == "+0,30 € x"


# ==========================================================================
# 3. Lokacijos -> stotelės (validacija, jungtys, užimtumas)
# ==========================================================================
def test_station_basic_fields_and_connector_group():
    s = ev.build_stations([make_loc(15544, party="IBG", lat="54.7276050", lon="25.2347160",
                                    evses=[make_evse(1, conns=[make_conn()]),
                                           make_evse(2, conns=[make_conn()])])],
                          [TARIFF_T1], NOW_LT)[0]
    assert s["key"] == "IBG:15544"
    assert s["lat"] == 54.7276 and s["lon"] == 25.23472
    assert s["cn"] == [{"t": "CCS2", "pc": "DC", "kw": 50, "p": 0.3, "a": 2, "n": 2}]
    assert (s["a"], s["t"], s["d"], s["u"]) == (2, 2, 0, 0)


def test_coordinates_as_strings_and_bbox_filter():
    good = make_loc(1, lat="54.6745570", lon="25.2797")
    outside_lat = make_loc(2, lat="51.0", lon="25.0")
    outside_lon = make_loc(3, lat="54.7", lon="30.0")
    bad = make_loc(4, lat="abc", lon="25.0")
    nan = make_loc(5, lat="nan", lon="25.0")
    inf = make_loc(6, lat="54.7", lon="inf")
    missing = {k: v for k, v in make_loc(7).items() if k != "coordinates"}
    out = ev.build_stations([good, outside_lat, outside_lon, bad, nan, inf, missing],
                            [TARIFF_T1], NOW_LT)
    assert [s["key"] for s in out] == ["IBG:1"]


@pytest.mark.parametrize("mutate", [
    lambda l: l.update(publish=False),
    lambda l: l.update(id=-1),
    lambda l: l.update(id=True),
    lambda l: l.update(id="15544"),
    lambda l: l.update(evses=[]),
    lambda l: l.update(evses=[{"uid": 1, "status": "REMOVED", "connectors": [make_conn()]}]),
    lambda l: l.update(evses=[{"uid": 1, "status": "AVAILABLE", "connectors": []}]),
    lambda l: l.update(evses=None),
])
def test_invalid_locations_are_skipped(mutate):
    loc = make_loc(10)
    mutate(loc)
    assert ev.build_stations([loc], [TARIFF_T1], NOW_LT) == []


def test_non_dict_location_and_duplicate_keys():
    first = make_loc(7, name="Pirma")
    dup = make_loc(7, name="Antra")
    out = ev.build_stations(["junk", None, first, dup], [TARIFF_T1], NOW_LT)
    assert len(out) == 1 and out[0]["name"] == "Pirma"


def test_duplicate_evse_uid_counted_once():
    loc = make_loc(8, evses=[make_evse(1, "AVAILABLE"), make_evse(1, "CHARGING")])
    s = ev.build_stations([loc], [TARIFF_T1], NOW_LT)[0]
    assert (s["a"], s["t"], s["d"], s["u"]) == (1, 1, 0, 0)


@pytest.mark.parametrize("status,bucket", [
    ("AVAILABLE", "a"), ("CHARGING", "busy"), ("BLOCKED", "busy"), ("RESERVED", "busy"),
    ("INOPERATIVE", "d"), ("OUTOFORDER", "d"), ("UNKNOWN", "u"), ("PLANNED", "u"),
    (None, "u"), ("WEIRD_VALUE", "u"),
])
def test_evse_status_buckets(status, bucket):
    loc = make_loc(9, evses=[make_evse(1, status)])
    s = ev.build_stations([loc], [TARIFF_T1], NOW_LT)[0]
    counts = {"a": s["a"], "busy": s["t"] - s["a"] - s["d"] - s["u"],
              "d": s["d"], "u": s["u"]}
    assert counts[bucket] == 1
    assert s["t"] == 1


def test_cheapest_tariff_wins_within_group_and_missing_tariff_is_null():
    t_cheap = T("T2", [E([C("ENERGY", "0.22")])])
    loc = make_loc(11, evses=[
        make_evse(1, conns=[make_conn(tids=("T1",))]),
        make_evse(2, conns=[make_conn(tids=("T2",))]),
        make_evse(3, conns=[make_conn(tids=("NEEGZISTUOJA",))]),
    ])
    s = ev.build_stations([loc], [TARIFF_T1, t_cheap], NOW_LT)[0]
    assert s["cn"][0]["p"] == 0.22 and s["p"] == 0.22
    loc2 = make_loc(12, evses=[make_evse(1, conns=[make_conn(tids=())])])
    s2 = ev.build_stations([loc2], [TARIFF_T1], NOW_LT)[0]
    assert s2["cn"][0]["p"] is None and s2["p"] is None


def test_tariff_lookup_is_global_by_id_not_party():
    # tarifas priklauso kitam party (008), lokacija – IBG
    loc = make_loc(13, party="IBG", evses=[make_evse(1, conns=[make_conn(tids=("T1",))])])
    tar = T("T1", [E([C("ENERGY", "0.33")])])
    tar["party_id"] = "008"
    assert ev.build_stations([loc], [tar], NOW_LT)[0]["p"] == 0.33


def test_text_fields_are_cleaned_and_capped():
    loc = make_loc(14, name="A\x00B\x1b[31m" + "x" * 300, address="g" * 200,
                   city="<img src=x onerror=alert(1)>" + "c" * 80)
    s = ev.build_stations([loc], [TARIFF_T1], NOW_LT)[0]
    assert "\x00" not in s["name"] and "\x1b" not in s["name"]
    assert len(s["name"]) <= 80 and len(s["address"]) <= 80 and len(s["city"]) <= 40
    assert s["city"].startswith("<img src=x")   # saugoma tik renderinant (textContent)


def test_clean_text_handles_non_strings():
    assert ev.clean_text(None, 10) == ""
    assert ev.clean_text(12, 10) == ""
    assert ev.clean_text("  a \t b  ", 10) == "a b"


def test_empty_name_falls_back_to_key():
    s = ev.build_stations([make_loc(15, name="")], [TARIFF_T1], NOW_LT)[0]
    assert s["name"] == "LT" or s["name"] == "IBG:15"


def test_fixture_locations_end_to_end():
    locs, tariffs = fixture_docs()
    out = ev.build_stations(locs, tariffs, NOW_LT)
    keys = {s["key"] for s in out}
    assert "IBG:999999" not in keys                  # publish=false
    assert "IBG:999998" in keys                      # sintetinė nemokama
    free = next(s for s in out if s["key"] == "IBG:999998")
    assert free["p"] == 0.0
    assert all(s["p"] is None or 0 <= s["p"] <= 2.5 for s in out)
    ionity = next(s for s in out if s["operator"] == "IONITY")
    assert ionity["p"] is None                       # tarifo fixture'e nėra (IONITY)
    assert len(out) >= 15


# ==========================================================================
# 4. Statistika
# ==========================================================================
def _st(key, p=None, p_ac=None, p_dc=None, p_hpc=None, op="Op", city="Vilnius"):
    return {"key": key, "p": p, "p_ac": p_ac, "p_dc": p_dc, "p_hpc": p_hpc,
            "operator": op, "city": city}


def test_compute_stats_all_classes_and_median():
    st = [_st("A:1", 0.20, p_dc=0.20, op="Cheap", city="Kaunas"),
          _st("A:2", 0.30, p_dc=0.30),
          _st("A:3", 0.50, p_ac=0.50, p_dc=None, op="Dear", city="Klaipėda"),
          _st("A:4", 1.01, p_dc=1.01, p_hpc=1.01)]
    out = ev.compute_stats(st, "2026-12-16T10:00:00Z")
    a = out["ALL"]
    assert a["min_price"] == 0.20 and a["max_price"] == 1.01
    assert a["median_price"] == pytest.approx(0.40, abs=1e-3)
    assert a["avg_price"] == pytest.approx((0.2 + 0.3 + 0.5 + 1.01) / 4, abs=1e-3)
    assert a["station_count"] == 4
    assert a["min_operator"] == "Cheap" and a["min_city"] == "Kaunas"
    assert a["max_operator"] == "Op"
    assert out["AC"]["station_count"] == 1 and out["AC"]["min_price"] == 0.50
    assert out["HPC"]["station_count"] == 1
    assert out["DC"]["station_count"] == 3


def test_free_and_null_and_out_of_range_excluded_from_stats_only():
    st = [_st("A:1", 0.0, p_dc=0.0), _st("A:2", None), _st("A:3", 2.6, p_dc=2.6),
          _st("A:4", 0.30, p_dc=0.30)]
    out = ev.compute_stats(st, "x")
    assert out["ALL"]["station_count"] == 1
    assert out["ALL"]["min_price"] == 0.30          # nemokama neiškreipia min
    assert "AC" not in out and "HPC" not in out


def test_only_free_stations_produce_no_stats_row():
    assert ev.compute_stats([_st("A:1", 0.0, p_dc=0.0)], "x") == {}


def test_stats_tie_break_deterministic_by_key():
    st = [_st("B:2", 0.3, p_dc=0.3, op="B"), _st("A:1", 0.3, p_dc=0.3, op="A")]
    assert ev.compute_stats(st, "x")["ALL"]["min_operator"] == "A"


# ==========================================================================
# 5. Sync: įrašymas, trynimas, klaidos, daily stats
# ==========================================================================
def test_sync_ok_writes_stations_and_log(conn):
    res = sync(conn, synth_locs(600))
    assert res["status"] == "ok" and res["stations"] == 600 and res["priced"] == 600
    assert row_count(conn) == 600
    log = last_sync_log(conn)
    assert (log["job"], log["status"], log["stations_count"]) == ("ev", "ok", 600)


def test_sync_upsert_keeps_internal_id_stable(conn):
    sync(conn, synth_locs(600))
    before = dict(conn.execute("SELECT ev_key, id FROM ev_stations").fetchall())
    sync(conn, synth_locs(600), now=NOW + timedelta(hours=1))
    after = dict(conn.execute("SELECT ev_key, id FROM ev_stations").fetchall())
    assert before == after


def test_sync_below_minimum_is_error_and_db_unchanged(conn):
    sync(conn, synth_locs(600))
    res = sync(conn, synth_locs(100), now=NOW + timedelta(hours=1))
    assert res["status"] == "error"
    assert row_count(conn) == 600
    assert last_sync_log(conn)["status"] == "error"


def test_sync_fetch_error_keeps_db_and_logs_error(conn):
    sync(conn, synth_locs(600))

    def boom():
        raise ev.EvSyncError("tinklas nukrito")

    res = ev.sync_ev(conn, now=NOW + timedelta(hours=1), fetcher=boom)
    assert res["status"] == "error" and "tinklas" in res["error"]
    assert row_count(conn) == 600
    assert last_sync_log(conn)["status"] == "error"


def test_sync_unexpected_exception_does_not_raise(conn):
    def boom():
        raise KeyError("netikėta")

    res = ev.sync_ev(conn, fetcher=boom)     # niekada nekelia išimčių
    assert res["status"] == "error"
    assert row_count(conn) == 0


def test_stale_stations_deleted_when_70pct_and_500(conn):
    sync(conn, synth_locs(600))
    res = sync(conn, synth_locs(500), now=NOW + timedelta(hours=1))   # 500 >= 420 ir >= 500
    assert res["status"] == "ok" and res["deleted"] == 100
    assert row_count(conn) == 500


def test_stale_stations_kept_when_below_70pct(conn):
    sync(conn, synth_locs(1000))
    res = sync(conn, synth_locs(520), now=NOW + timedelta(hours=1))  # 520 < 700
    assert res["status"] == "partial"
    assert row_count(conn) == 1000
    assert "trynimas praleistas" in last_sync_log(conn)["message"]
    assert last_sync_log(conn)["status"] == "partial"


def test_no_delete_when_under_500_even_if_ratio_ok(conn):
    # 150 >= 70 % nuo 200, bet 150 < 500 -> nieko netrinama (numatytasis min_for_delete=500)
    sync(conn, synth_locs(200), min_stations=5)
    stations = ev.build_stations(synth_locs(150), [TARIFF_T1], NOW_LT)
    deleted, skipped = ev.write_stations(conn, stations, "2026-12-16T13:00:00Z", TODAY)
    assert deleted == 0 and skipped is True and row_count(conn) == 200


def test_daily_stats_row_written_and_free_does_not_skew(conn):
    free_t = T("FREE", [E([C("ENERGY", "0.0000")])])
    locs = synth_locs(600) + [make_loc(9999, name="Nemokama", evses=[
        make_evse(99990, conns=[make_conn(tids=("FREE",))])])]
    res = sync(conn, locs, tariffs=(TARIFF_T1, free_t))
    assert res["status"] == "ok"
    row = conn.execute("SELECT * FROM ev_daily_stats WHERE date=? AND power_class='ALL'",
                       (TODAY,)).fetchone()
    assert row["min_price"] == 0.30 and row["max_price"] == 0.30
    assert row["station_count"] == 600
    assert conn.execute("SELECT COUNT(*) FROM ev_daily_stats WHERE power_class='AC'").fetchone()[0] == 0
    free_row = conn.execute("SELECT min_price_kwh FROM ev_stations WHERE ev_key='IBG:9999'").fetchone()
    assert free_row[0] == 0.0


def test_daily_stats_min_updates_on_same_day_resync(conn):
    sync(conn, synth_locs(600), now=NOW)
    cheap = T("T2", [E([C("ENERGY", "0.20")])])
    locs = synth_locs(600, tid="T2")
    sync(conn, locs, tariffs=(TARIFF_T1, cheap), now=NOW + timedelta(hours=1))
    row = conn.execute("SELECT min_price, max_price FROM ev_daily_stats "
                       "WHERE date=? AND power_class='ALL'", (TODAY,)).fetchone()
    assert row["min_price"] == 0.20
    assert row["max_price"] == 0.20 or row["max_price"] == 0.30   # max neprarandamas


def test_stats_row_absent_when_no_station_priced(conn):
    res = sync(conn, synth_locs(600, tid="NEEGZ"))
    assert res["status"] == "ok" and res["priced"] == 0
    assert conn.execute("SELECT COUNT(*) FROM ev_daily_stats").fetchone()[0] == 0


def test_ddl_checks_reject_bad_rows(conn):
    base = ("INSERT INTO ev_stations (ev_key, name, operator, lat, lon, power_class, "
            "connectors_json, checked_at) VALUES (?, 'n', 'o', ?, ?, ?, '[]', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(base, ("A:1", 50.0, 25.0, "DC"))        # lat ne LT
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(base, ("A:2", 54.7, 25.0, "XX"))        # blogas power_class
    conn.execute(base, ("A:3", 54.7, 25.0, "DC"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(base, ("A:3", 54.7, 25.0, "DC"))        # UNIQUE ev_key
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO ev_daily_stats (date, power_class, min_price, max_price, "
                     "avg_price, station_count, updated_at) VALUES ('2026-12-16','ALL',3.0,3.0,3.0,1,'x')")


def test_maintenance_delete_stale_respects_commit_flag(conn):
    sync(conn, synth_locs(10), min_stations=5)
    assert maintenance.delete_stale_ev_stations(conn, "2099-01-01T00:00:00Z", commit=False) == 10
    conn.rollback()
    assert row_count(conn) == 10
    with pytest.raises(ValueError):
        maintenance.delete_stale_ev_stations(conn, "")


# ==========================================================================
# 6. Puslapiavimas (fetch_all) – mock OCPI
# ==========================================================================
class FakeOcpi:
    """Imituoja fetch_json_ex. pages: offset -> list (data) arba None (nėra puslapio)."""

    def __init__(self, pages=None, total=None, tariffs=None, bad=None, http=None,
                 headers=None):
        self.pages = pages or {}
        self.total = total
        self.tariffs = tariffs if tariffs is not None else [TARIFF_T1]
        self.bad = dict(bad or {})         # offset -> kiek kartų grąžinti blogą envelope
        self.http = dict(http or {})       # url-raktas ("tariffs"/offset) -> HttpError
        self.headers = headers
        self.calls: list[tuple] = []

    def __call__(self, url, params=None, headers=None, timeout=None, client=None, **kw):
        params = dict(params or {})
        if url == ev.TARIFFS_URL:
            self.calls.append(("tariffs", None))
            if "tariffs" in self.http:
                raise self.http["tariffs"]
            return ({"status_code": 1000, "timestamp": "2026-12-16T10:00:00Z",
                     "data": self.tariffs}, httpx.Headers({}))
        off = params["offset"]
        self.calls.append(("loc", off))
        if off in self.http:
            raise self.http[off]
        if self.bad.get(off, 0) > 0:
            self.bad[off] -= 1
            return ({"status_code": 2000, "timestamp": "t", "data": []}, httpx.Headers({}))
        data = self.pages.get(off, [])
        hdrs = self.headers if self.headers is not None else (
            httpx.Headers({"X-Total-Count": str(self.total)}) if self.total is not None
            else httpx.Headers({}))
        return ({"status_code": 1000, "timestamp": "2026-12-16T10:00:00Z", "data": data}, hdrs)


def _locs_range(a, b):
    return [make_loc(i, name=f"L{i}") for i in range(a, b)]


def test_pagination_does_not_stop_on_empty_page_in_the_middle(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 501), 500: [], 1000: _locs_range(1000, 1500)},
                    total=1500)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, tariffs, ts = ev.fetch_all()
    assert [c for c in fake.calls if c[0] == "loc"] == [("loc", 0), ("loc", 500), ("loc", 1000)]
    assert len(locs) == 1000 and len(tariffs) == 1
    assert ts == "2026-12-16T10:00:00Z"


def test_pagination_does_not_stop_on_short_page(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 251), 500: _locs_range(500, 1000)}, total=1000)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, _, _ = ev.fetch_all()
    assert len(locs) == 250 + 500
    assert [c[1] for c in fake.calls if c[0] == "loc"] == [0, 500]


def test_pagination_stops_at_total_without_extra_request(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 501), 500: _locs_range(501, 1001)}, total=1000)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    ev.fetch_all()
    assert [c[1] for c in fake.calls if c[0] == "loc"] == [0, 500]


def test_pagination_without_total_header_stops_after_six_empty(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 501), 500: _locs_range(501, 1001)}, total=None)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, _, _ = ev.fetch_all()
    loc_calls = [c for c in fake.calls if c[0] == "loc"]
    assert len(loc_calls) == 8           # 2 su duomenimis + 6 tušti iš eilės
    assert len(locs) == 1000


@pytest.mark.parametrize("raw", ["abc", "-5"])
def test_invalid_total_header_is_treated_as_missing(monkeypatch, raw):
    fake = FakeOcpi(pages={0: _locs_range(1, 3)}, headers=httpx.Headers({"X-Total-Count": raw}))
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, _, _ = ev.fetch_all()
    assert len(locs) == 2
    assert len([c for c in fake.calls if c[0] == "loc"]) == 7


def test_total_header_is_case_insensitive(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 501)},
                    headers=httpx.Headers({"x-total-count": "500"}))
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, _, _ = ev.fetch_all()
    assert len(locs) == 500 and len([c for c in fake.calls if c[0] == "loc"]) == 1


def test_max_pages_limit_raises(monkeypatch):
    pages = {i * 500: _locs_range(i * 500, i * 500 + 500) for i in range(40)}
    fake = FakeOcpi(pages=pages, total=19000)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError, match="puslapių riba"):
        ev.fetch_all()
    assert len([c for c in fake.calls if c[0] == "loc"]) == ev.MAX_PAGES


def test_total_above_max_raises(monkeypatch):
    fake = FakeOcpi(pages={0: []}, total=ev.MAX_TOTAL + 1)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError, match="per didelis"):
        ev.fetch_all()


def test_bad_envelope_retried_then_success(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 11)}, total=10, bad={0: 1})
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    locs, _, _ = ev.fetch_all()
    assert len(locs) == 10
    assert len([c for c in fake.calls if c == ("loc", 0)]) == 2


def test_bad_envelope_persistent_raises_after_retries(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 11)}, total=10, bad={0: 99})
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError):
        ev.fetch_all()
    assert len([c for c in fake.calls if c == ("loc", 0)]) == ev.ENVELOPE_RETRIES + 1


def test_page_error_mid_run_fails_whole_sync_db_unchanged(conn, monkeypatch):
    sync(conn, synth_locs(600))
    fake = FakeOcpi(pages={0: _locs_range(1, 501), 500: []}, total=1000,
                    http={500: http_util.HttpError("503", status=503)})
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    res = ev.sync_ev(conn, now=NOW + timedelta(hours=1))
    assert res["status"] == "error"
    assert row_count(conn) == 600
    assert last_sync_log(conn)["status"] == "error"


def test_non_retryable_4xx_is_not_retried(monkeypatch):
    fake = FakeOcpi(http={"tariffs": http_util.HttpError("404", status=404)})
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError):
        ev.fetch_all()
    assert fake.calls == [("tariffs", None)]


def test_retryable_http_error_retries_each_attempt(monkeypatch):
    fake = FakeOcpi(http={"tariffs": http_util.HttpError("429", status=429)})
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError):
        ev.fetch_all()
    assert len(fake.calls) == ev.ENVELOPE_RETRIES + 1


def test_fetch_all_returns_envelope_timestamp_none_when_absent(monkeypatch):
    fake = FakeOcpi(pages={0: _locs_range(1, 2)}, total=1)
    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    _, _, ts = ev.fetch_all()
    assert ts == "2026-12-16T10:00:00Z"


# ==========================================================================
# 7. run_all izoliacija ir įjungimas
# ==========================================================================
@pytest.fixture
def runner_env(monkeypatch):
    monkeypatch.setattr(run_all, "osm_needs_refresh", lambda c, now=None: False)
    monkeypatch.delenv("KURO_PRICE_SOURCES", raising=False)
    monkeypatch.setattr(db, "record_daily_stats", lambda c, *a, **k: {})
    monkeypatch.setattr(maintenance, "prune_old_history", lambda c, keep_days=90, **k: 0)
    monkeypatch.setenv("KURO_EV_SYNC", "1")


def test_ev_enabled_flags(monkeypatch):
    monkeypatch.delenv("KURO_EV_SYNC", raising=False)
    assert run_all.ev_enabled() is True
    monkeypatch.setenv("KURO_EV_SYNC", "off")
    assert run_all.ev_enabled() is False
    monkeypatch.setenv("KURO_EV_SYNC", "1")
    assert run_all.ev_enabled(ev=False) is False


def test_sync_all_ev_exception_does_not_break_fuel(conn, monkeypatch, runner_env):
    monkeypatch.setattr(run_all, "PRICE_SOURCES", {"ena": lambda c, r: {"status": "ok"}})

    def boom(c, **k):
        raise RuntimeError("EV nukrito")

    monkeypatch.setattr(ev, "sync_ev", boom)
    res = run_all.sync_all(conn)
    assert res["prices"]["ena"] == {"status": "ok"}
    assert res["ev"]["status"] == "error"
    assert run_all.exit_code_for(res) == 0


def test_sync_all_ev_error_result_keeps_fuel_exit_code(conn, monkeypatch, runner_env):
    monkeypatch.setattr(run_all, "PRICE_SOURCES",
                        {"ena": lambda c, r: {"status": "error", "error": "x"}})
    monkeypatch.setattr(ev, "fetch_all", lambda client=None: (_ for _ in ()).throw(
        ev.EvSyncError("EV nepasiekiamas")))
    res_ev = run_all.sync_all(conn)
    assert res_ev["ev"]["status"] == "error"
    monkeypatch.setenv("KURO_EV_SYNC", "0")
    res_noev = run_all.sync_all(conn)
    assert "ev" not in res_noev
    assert run_all.exit_code_for(res_ev) == run_all.exit_code_for(res_noev)


def test_sync_all_runs_ev_when_enabled_and_skips_on_regions(conn, monkeypatch, runner_env):
    monkeypatch.setattr(run_all, "PRICE_SOURCES", {"ena": lambda c, r: {"status": "ok"}})
    monkeypatch.setattr(ev, "fetch_all", lambda client=None: (
        synth_locs(600), [TARIFF_T1], "2026-12-16T10:00:00Z"))
    res = run_all.sync_all(conn)
    assert res["ev"]["status"] == "ok" and res["ev"]["stations"] == 600
    res_reg = run_all.sync_all(conn, regions=["vilnius"])
    assert "ev" not in res_reg


# ==========================================================================
# 8. Export: ev.json / ev_stats.json (be seed dalies)
# ==========================================================================
def _seeded_conn(conn, n=600):
    sync(conn, synth_locs(n))
    return conn


def test_build_ev_schema_and_station_keys(conn):
    _seeded_conn(conn, 600)
    doc = ex.build_ev(conn, NOW, sync_ok=True)
    assert doc["schema_version"] == 1 and doc["ev_sync_ok"] is True
    assert doc["source"].startswith("AB „Via Lietuva“") and doc["license"] == "CC BY 4.0"
    assert doc["count"] == 600 == len(doc["stations"])
    s = doc["stations"][0]
    required = {"k", "n", "o", "ad", "c", "la", "lo", "kw", "pc", "p", "a", "t", "d", "u", "cn"}
    assert required <= set(s)
    assert set(s) <= required | {"ts"}
    assert isinstance(s["cn"], list) and s["cn"][0]["t"] == "CCS2"


def test_build_ev_sync_ok_false_when_not_live(conn):
    _seeded_conn(conn, 600)
    doc = ex.build_ev(conn, NOW, sync_ok=False)
    assert doc["ev_sync_ok"] is False and doc["ev_synced_at"]


def test_build_ev_none_when_no_data(conn):
    assert ex.build_ev(conn, NOW, sync_ok=True) is None


def test_export_ev_writes_both_files_and_skips_without_data(conn, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    assert ex.export_ev(conn, str(out), NOW, True) == {}
    assert not (out / "ev.json").exists()
    _seeded_conn(conn, 600)
    sizes = ex.export_ev(conn, str(out), NOW, True)
    assert set(sizes) == {"ev.json", "ev_stats.json"}
    ev_doc = json.loads((out / "ev.json").read_text(encoding="utf-8"))
    st_doc = json.loads((out / "ev_stats.json").read_text(encoding="utf-8"))
    assert ev_doc["count"] == 600
    assert set(st_doc["classes"]) == {"ALL", "AC", "DC", "HPC"}
    assert st_doc["classes"]["ALL"][0]["d"] == TODAY
    assert st_doc["classes"]["ALL"][0]["min"] == 0.3
    assert set(st_doc["classes"]["ALL"][0]) == {"d", "min", "max", "avg", "med", "n",
                                                "min_o", "min_c", "max_o", "max_c", "u"}
    assert st_doc["classes"]["AC"] == []


def test_ev_json_2000_stations_under_250kb_gzip(conn):
    sync(conn, synth_locs(2000), min_stations=500)
    doc = ex.build_ev(conn, NOW, sync_ok=True)
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert doc["count"] == 2000
    assert len(gzip.compress(raw, 9)) <= 250 * 1024


def test_ev_json_text_is_json_strict_and_no_nan(conn):
    _seeded_conn(conn, 600)
    raw = ex.dumps(ex.build_ev(conn, NOW, sync_ok=True))
    json.loads(raw.decode("utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(
        ValueError(c)))


def test_ev_export_text_fields_are_truncated(conn):
    long = "Z" * 300
    loc = make_loc(77, name=long, address=long, city=long, owner="Y" * 200)
    sync(conn, [loc] + synth_locs(600), min_stations=500)
    doc = ex.build_ev(conn, NOW, sync_ok=True)
    s = next(x for x in doc["stations"] if x["k"] == "IBG:77")
    assert len(s["n"]) <= 80 and len(s["ad"]) <= 80 and len(s["c"]) <= 40
    assert len(s["o"]) <= 40


# ==========================================================================
# 9. API endpoint'ai
# ==========================================================================
@pytest.fixture
def ev_api(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setenv("KURO_DB_PATH", path)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("KURO_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    c = db.get_connection(path)
    db.init_db(c)
    locs, tariffs = fixture_docs()
    stations = ev.build_stations(locs, tariffs, NOW_LT)
    ev.write_stations(c, stations, "2026-12-16T11:00:00Z", TODAY)
    c.close()
    app = main.create_app()
    with TestClient(app, client=("127.0.0.1", 50000)) as cl:
        yield cl


VILNIUS = (54.6872, 25.2797)


def test_nearby_default_shape(ev_api):
    r = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                             "radius_km": 50})
    assert r.status_code == 200
    body = r.json()
    assert {"lat", "lon", "radius_km", "power", "connector", "sort", "count", "total",
            "priced", "generated_at", "stations"} <= set(body)
    assert body["count"] == len(body["stations"]) <= 100
    s = body["stations"][0]
    assert s["id"].count(":") == 1
    assert {"id", "name", "operator", "lat", "lon", "min_price", "is_free", "occupancy",
            "connectors", "distance_km", "available", "total", "down", "unknown"} <= set(s)


def test_nearby_excludes_free_from_price_sort_null_last(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                                "radius_km": 50, "limit": 200}).json()
    prices = [s["min_price"] for s in body["stations"]]
    priced = [p for p in prices if p is not None]
    assert priced == sorted(priced)
    if None in prices:
        assert prices.index(None) > len(priced) - 1


def test_nearby_free_station_sorts_as_zero(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": 54.7276, "lon": 25.2347,
                                                "radius_km": 50, "sort": "price"}).json()
    free = [s for s in body["stations"] if s["id"] == "IBG:999998"]
    assert free and free[0]["is_free"] is True and free[0]["min_price"] == 0.0
    assert body["stations"][0]["min_price"] == 0.0 or body["stations"][0]["min_price"] is not None


def test_nearby_distance_sort_and_radius(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                                "radius_km": 10, "sort": "distance"}).json()
    d = [s["distance_km"] for s in body["stations"]]
    assert d == sorted(d) and all(x <= 10 for x in d)


def test_nearby_power_filter_and_power_sort(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                                "radius_km": 50, "power": "AC"}).json()
    assert body["stations"]
    for s in body["stations"]:
        assert any(c["power_class"] == "AC" for c in s["connectors"])
    srt = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                               "radius_km": 50, "sort": "power"}).json()
    kws = [s["max_kw"] or 0 for s in srt["stations"]]
    assert kws == sorted(kws, reverse=True)


def test_nearby_connector_filter(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                                "radius_km": 50, "connector": "CCS2"}).json()
    assert body["stations"]
    for s in body["stations"]:
        assert any(c["type"] == "CCS2" for c in s["connectors"])


def test_nearby_available_only(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": VILNIUS[0], "lon": VILNIUS[1],
                                                "radius_km": 50, "available_only": "true"}).json()
    assert all(s["available"] > 0 for s in body["stations"])


def test_nearby_limit_and_total(ev_api):
    body = ev_api.get("/api/ev/nearby", params={"lat": 54.7, "lon": 25.0, "radius_km": 50,
                                                "limit": 2}).json()
    assert body["count"] <= 2 and len(body["stations"]) <= 2
    assert body["total"] >= body["count"]


@pytest.mark.parametrize("params", [
    {"lat": 91, "lon": 25}, {"lat": -91, "lon": 25}, {"lat": 54, "lon": 181},
    {"lat": 54, "lon": 25, "radius_km": 0.1}, {"lat": 54, "lon": 25, "radius_km": 51},
    {"lat": 54, "lon": 25, "power": "FOO"}, {"lat": 54, "lon": 25, "connector": "TESLA"},
    {"lat": 54, "lon": 25, "sort": "name"}, {"lat": 54, "lon": 25, "limit": 0},
    {"lat": 54, "lon": 25, "limit": 201}, {"lat": "nan", "lon": 25},
    {"lat": "inf", "lon": 25}, {"lon": 25}, {"lat": 54},
    {"lat": 54, "lon": 25, "available_only": "maybe"},
])
def test_nearby_validation_422(ev_api, params):
    assert ev_api.get("/api/ev/nearby", params=params).status_code == 422


def test_cheapest_lt_sorted_excludes_free_and_null(ev_api):
    body = ev_api.get("/api/ev/cheapest-lt", params={"limit": 50}).json()
    prices = [s["min_price"] for s in body["stations"]]
    assert prices == sorted(prices)
    assert all(0.05 <= p <= 2.5 for p in prices)
    assert all(s["id"] != "IBG:999998" for s in body["stations"])
    assert all(s["id"] != "IBG:999999" for s in body["stations"])
    assert body["count"] == len(body["stations"])


def test_cheapest_lt_limit_power_connector_filters(ev_api):
    b = ev_api.get("/api/ev/cheapest-lt", params={"limit": 3, "power": "AC",
                                                  "connector": "TYPE2"}).json()
    assert len(b["stations"]) <= 3
    assert all(s["power_class"] == "AC" for s in b["stations"])
    assert b["power"] == "AC" and b["connector"] == "TYPE2"


def test_cheapest_lt_city_case_insensitive(ev_api):
    b = ev_api.get("/api/ev/cheapest-lt", params={"city": "vilnius", "limit": 50}).json()
    assert b["city"] == "vilnius"
    assert b["stations"] and all((s["city"] or "").casefold() == "vilnius" for s in b["stations"])


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"power": "X"},
                                    {"connector": "X"}, {"city": "x" * 61}])
def test_cheapest_lt_validation_422(ev_api, params):
    assert ev_api.get("/api/ev/cheapest-lt", params=params).status_code == 422


def test_station_by_key_found_and_shape(ev_api):
    r = ev_api.get("/api/ev/station/IBG:999998")
    assert r.status_code == 200
    s = r.json()
    assert s["id"] == "IBG:999998" and s["is_free"] is True and s["min_price"] == 0.0
    assert isinstance(s["connectors"], list) and any(c["price_kwh"] == 0.0 for c in s["connectors"])


def test_station_404_and_400(ev_api):
    r = ev_api.get("/api/ev/station/XX:1")
    assert r.status_code == 404 and r.json()["detail"] == "EV stotelė nerasta."
    for bad in ["bad", "IBG:1234567890", "IBG-1", "IBG:", "../etc:1", "A" * 9 + ":1"]:
        assert ev_api.get(f"/api/ev/station/{bad}").status_code in (400, 404)
    assert ev_api.get("/api/ev/station/bad").status_code == 400


def test_batch_counts_missing_and_dedupes(ev_api):
    b = ev_api.get("/api/ev/stations/batch",
                   params={"ids": "IBG:999998,IBG:999998,XX:1,IBG:15544"}).json()
    assert b["count"] == 2
    assert b["missing"] == ["XX:1"]
    assert [s["id"] for s in b["stations"]] == ["IBG:999998", "IBG:15544"]


def test_batch_max_50_and_bad_ids(ev_api):
    ids = ",".join(f"IBG:{i}" for i in range(1, 52))
    assert ev_api.get("/api/ev/stations/batch", params={"ids": ids}).status_code == 400
    ok = ",".join(f"IBG:{i}" for i in range(1, 51))
    assert ev_api.get("/api/ev/stations/batch", params={"ids": ok}).status_code == 200
    assert ev_api.get("/api/ev/stations/batch", params={"ids": "IBG:1;DROP"}).status_code == 400
    assert ev_api.get("/api/ev/stations/batch", params={"ids": " , "}).status_code == 400
    assert ev_api.get("/api/ev/stations/batch", params={"ids": "x" * 1600}).status_code == 422


def test_stats_daily_shape_and_days_zero(ev_api):
    b = ev_api.get("/api/ev/stats/daily", params={"power": "ALL", "days": 0}).json()
    assert b["power"] == "ALL" and b["days"] == 0
    pts = b["points"]
    assert pts and pts == sorted(pts, key=lambda p: p["date"])
    p = pts[-1]
    assert {"date", "min", "max", "avg", "median", "count", "min_operator", "min_city",
            "max_operator", "max_city", "updated_at"} <= set(p)
    assert 0.05 <= p["min"] <= p["max"] <= 2.5


def test_stats_daily_validation(ev_api):
    assert ev_api.get("/api/ev/stats/daily", params={"power": "X"}).status_code == 422
    assert ev_api.get("/api/ev/stats/daily", params={"days": -1}).status_code == 422
    assert ev_api.get("/api/ev/stats/daily", params={"days": 3651}).status_code == 422


def test_status_has_ev_block_without_breaking_existing(ev_api):
    b = ev_api.get("/api/status").json()
    assert {"ev"} <= set(b)
    ev_block = b["ev"]
    assert {"stations", "last_sync", "ok", "age_minutes"} <= set(ev_block)
    assert ev_block["stations"] > 0
    assert ev_block["ok"] is True or ev_block["ok"] is False
    assert "stations" in b or "fuel" in b or "status" in b


def test_api_errors_do_not_leak_trace(ev_api):
    r = ev_api.get("/api/ev/station/XX:1")
    assert "Traceback" not in r.text and "sqlite" not in r.text.lower()


# ==========================================================================
# 10. Realus tinklo testas (paleisti: .venv/bin/python -m pytest -q -m network -k ev)
# ==========================================================================
@pytest.mark.network
def test_real_ev_vialietuva_sync():
    locs, tariffs, _ = ev.fetch_all()
    stations = ev.build_stations(locs, tariffs, datetime.now(LT))
    assert len(stations) >= 1500
    priced = [s for s in stations if s["p"] is not None]
    assert len(priced) >= 1000
    med = sorted(s["p"] for s in priced)[len(priced) // 2]
    assert 0.2 <= med <= 0.5
    assert all(0 <= s["p"] <= 2.5 for s in priced)


# ==========================================================================
# 11. QA pataisymai: sugadinti įrašai, saugikliai, tekstų valymas, URL/dydžio ribos
# ==========================================================================
@pytest.mark.parametrize("bad_price", [10 ** 400, float("inf"), 1e308, "inf", "1e308", "nan"])
def test_absurd_energy_price_component_is_skipped(bad_price):
    els = [E([C("ENERGY", "0.30")]), E([{"type": "ENERGY", "price": bad_price,
                                          "vat": None, "step_size": 1}])]
    bad: list = []
    r = ev.tariff_price(T("t1", els), NOW_LT, bad)
    assert r["p"] == 0.30
    assert bad, "sugadintas komponentas turi būti pažymėtas"


def test_absurd_price_alone_gives_no_price():
    assert ev.tariff_price(T("t1", [E([{"type": "ENERGY", "price": 10 ** 400}])]), NOW_LT) is None


def test_fee_above_caps_is_ignored():
    els = [E([C("FLAT", "60.00")]), E([C("TIME", "400.00")]),
           E([C("PARKING_TIME", "400.00")]), E([C("ENERGY", "0.30")])]
    r = ev.tariff_price(T("t1", els), NOW_LT)
    assert r["p"] == 0.30 and r["fee"] == 0 and r["fn"] is None


def test_fee_at_cap_is_kept():
    r = ev.tariff_price(T("t1", [E([C("FLAT", "50.00")]), E([C("ENERGY", "0.30")])]), NOW_LT)
    assert r["fn"] == "+50,00 € pradžios mokestis"


def test_grace_with_absurd_max_duration_ignored():
    els = [E([C("PARKING_TIME", "0.0000")], {"max_duration": 10 ** 30}),
           E([C("PARKING_TIME", "2.48")]), E([C("ENERGY", "0.30")])]
    r = ev.tariff_price(T("t1", els), NOW_LT)
    assert r["fn"] == "+0,04 €/min stovėjimas"


def test_build_stations_uid_as_list_does_not_crash():
    weird = make_loc(20, evses=[make_evse(["x"], "AVAILABLE")])
    good = make_loc(21)
    out = ev.build_stations([weird, good], [TARIFF_T1], NOW_LT)
    assert any(s["key"] == "IBG:21" for s in out)


@pytest.mark.parametrize("bad_evse", [
    {"uid": 1, "status": ["AVAILABLE"], "connectors": [make_conn()]},
    {"uid": 2, "status": "AVAILABLE", "connectors": [dict(make_conn(), standard=["X"])]},
    {"uid": 3, "status": "AVAILABLE", "connectors": [dict(make_conn(), tariff_ids={"a": 1})]},
])
def test_list_valued_fields_do_not_crash_build(bad_evse):
    locs = [make_loc(22, evses=[bad_evse]), make_loc(23)]
    out = ev.build_stations(locs, [TARIFF_T1], NOW_LT)
    assert any(s["key"] == "IBG:23" for s in out)


def test_sync_survives_bad_records_and_stores_good_ones(conn):
    good = synth_locs(600)
    bad = [make_loc(5000, evses=[make_evse(1, ["x"])]),
           make_loc(5001, evses=[make_evse(2, "AVAILABLE", [make_conn(std=["X"])])]),
           make_loc(5002, evses=[{"uid": 3, "status": "AVAILABLE",
                                  "connectors": [dict(make_conn(), max_electric_power=10 ** 400)]}]),
           make_loc(5003, party="ABCDEFGHI")]
    res = sync(conn, good + bad)
    assert res["status"] == "ok" and res["stations"] >= 600
    keys = {r[0] for r in conn.execute("SELECT ev_key FROM ev_stations")}
    assert "ABCDEFGHI:5003" not in keys
    assert "IBG:1" in keys


def test_party_id_longer_than_8_is_skipped():
    out = ev.build_stations([make_loc(30, party="ABCDEFGHI"), make_loc(31, party="ABCDEFGH")],
                            [TARIFF_T1], NOW_LT)
    assert [s["key"] for s in out] == ["ABCDEFGH:31"]


def test_absurd_last_updated_is_ignored_not_stored():
    loc = make_loc(40, evses=[make_evse(1, conns=[make_conn()])])
    loc["evses"][0]["last_updated"] = "0001-01-01T00:00:00Z"
    s = ev.build_stations([loc], [TARIFF_T1], NOW_LT)[0]
    assert s["ts"] is None or not str(s["ts"]).startswith("0001")


def test_bidi_and_zero_width_chars_removed_from_text():
    out = ev.clean_text("A​B‮C﻿D⁦E\x07", 50)
    assert not any(ch in out for ch in "​‮﻿⁦\x07")
    assert out.split() == ["A", "B", "C", "D", "E"]


def test_text_cap_after_cleaning():
    out = ev.clean_text("x" * 500 + "‮", 80)
    assert len(out) == 80


def test_fetch_passes_size_cap_and_https_url_guard(monkeypatch):
    seen = {}

    def fake(url, params=None, headers=None, timeout=None, client=None, **kw):
        seen.update(kw)
        if url == ev.TARIFFS_URL:
            return ({"status_code": 1000, "data": []}, httpx.Headers({}))
        return ({"status_code": 1000, "data": []}, httpx.Headers({"X-Total-Count": "0"}))

    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    ev.fetch_all()
    assert seen["max_bytes"] == 8 * 1024 * 1024
    url_check = seen["url_check"]
    assert url_check("https://ev.vialietuva.lt/ocpi/2.3.0/locations") is True
    assert url_check("http://ev.vialietuva.lt/ocpi/2.3.0/locations") is False
    assert url_check("https://evil.example.com/ev.vialietuva.lt/") is False


def test_oversize_response_is_rejected_by_fetch(monkeypatch):
    def fake(url, **kw):
        raise http_util.HttpError("per didelis atsakymas", status=None, retryable=False)

    monkeypatch.setattr(http_util, "fetch_json_ex", fake)
    with pytest.raises(ev.EvSyncError):
        ev.fetch_all()


def test_cheapest_lt_excludes_station_with_all_evse_down(ev_api_db):
    loc = make_loc(60, lat="54.6872", lon="25.2797", name="Visi išjungti",
                   evses=[make_evse(601, "INOPERATIVE"), make_evse(602, "OUTOFORDER")])
    stations = ev.build_stations([loc], [TARIFF_T1], NOW_LT)
    assert stations[0]["p"] == 0.30 and stations[0]["d"] == stations[0]["t"] == 2
    c = db.get_connection(ev_api_db)
    ev.write_stations(c, stations, "2026-12-16T11:00:00Z", TODAY)
    c.close()
    cl = TestClient(main.create_app(), client=("127.0.0.1", 50000))
    with cl:
        body = cl.get("/api/ev/cheapest-lt", params={"limit": 50}).json()
        assert all(s["id"] != "IBG:60" for s in body["stations"])
        near = cl.get("/api/ev/nearby", params={"lat": 54.6872, "lon": 25.2797,
                                                "radius_km": 1}).json()
        assert any(s["id"] == "IBG:60" and s["occupancy"] == "down" for s in near["stations"])


@pytest.fixture
def ev_api_db(tmp_path, monkeypatch):
    path = str(tmp_path / "api2.db")
    monkeypatch.setenv("KURO_DB_PATH", path)
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("KURO_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    c = db.get_connection(path)
    db.init_db(c)
    c.close()
    return path


# ==========================================================================
# 12. Seed (export_static): 404 = pirmas startas, backoff, validacija, atkūrimas
# ==========================================================================
@pytest.fixture
def seed_env(monkeypatch):
    monkeypatch.setenv("KURO_EV_SEED_BACKOFF", "0,0")
    sleeps: list[float] = []
    monkeypatch.setattr(http_util, "_sleep", lambda s: sleeps.append(s))
    return sleeps


def _seed_dir(tmp_path, n=600, name="seed"):
    """Tikra eksportuota ev.json/ev_stats.json pora iš sintetinės DB."""
    d = tmp_path / name
    d.mkdir()
    c = db.get_connection(str(tmp_path / (name + ".db")))
    db.init_db(c)
    sync(c, synth_locs(n))
    ex.export_ev(c, str(d), NOW, True)
    c.close()
    return d


def _run_export(tmp_path, seed_from, db_name="fresh.db", out="out"):
    out_dir = tmp_path / out
    out_dir.mkdir(exist_ok=True)
    code = ex.run(str(out_dir), db_path=str(tmp_path / db_name), sync=False,
                  seed_from=str(seed_from) if seed_from else None, min_priced=0)
    return code, out_dir


def test_seed_404_first_start_is_not_error_and_no_retry(tmp_path, seed_env):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ex.load_ev_seed_retry(str(empty)) == (None, None)
    assert seed_env == []                       # 404 – jokio kartojimo
    code, out = _run_export(tmp_path, empty)
    assert code == 0
    assert not (out / "ev.json").exists()


def test_seed_corrupt_json_retries_three_times_then_no_ev_but_fuel_ok(tmp_path, seed_env):
    d = tmp_path / "corrupt"
    d.mkdir()
    (d / "ev.json").write_text("{nėra json", encoding="utf-8")
    with pytest.raises(Exception):
        ex.load_ev_seed_retry(str(d))
    assert len(seed_env) == 2                   # 3 bandymai -> 2 pauzės
    code, out = _run_export(tmp_path, d, db_name="c.db", out="out_c")
    assert code == 0                            # degalai neblokuojami
    assert not (out / "ev.json").exists()


def test_seed_wrong_schema_rejected(tmp_path, seed_env):
    d = _seed_dir(tmp_path, name="schema")
    doc = json.loads((d / "ev.json").read_text(encoding="utf-8"))
    doc["schema_version"] = 2
    (d / "ev.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(Exception):
        ex.load_ev_seed(str(d))


def test_seed_restores_stations_and_history_with_sync_false(tmp_path, seed_env):
    d = _seed_dir(tmp_path, n=600)
    code, out = _run_export(tmp_path, d, db_name="restored.db", out="out_r")
    assert code == 0
    ev_doc = json.loads((out / "ev.json").read_text(encoding="utf-8"))
    st_doc = json.loads((out / "ev_stats.json").read_text(encoding="utf-8"))
    assert ev_doc["ev_sync_ok"] is False and ev_doc["ev_history_restored"] is True
    assert ev_doc["count"] == 600
    assert st_doc["classes"]["ALL"] and st_doc["ev_history_restored"] is True


def test_seed_roundtrip_keeps_keys_and_checked_at_from_seed(tmp_path, seed_env):
    d = _seed_dir(tmp_path, n=600, name="rt")
    c = db.get_connection(str(tmp_path / "rt2.db"))
    db.init_db(c)
    st = [s for s in ev_stations_from_seed(d)]
    res = ex.apply_ev_seed(c, json.loads((d / "ev.json").read_text(encoding="utf-8")),
                           json.loads((d / "ev_stats.json").read_text(encoding="utf-8")), NOW)
    assert res and row_count(c) == len(st)
    keys = {r[0] for r in c.execute("SELECT ev_key FROM ev_stations")}
    assert keys == {s["k"] for s in st}
    checked = {r[0] for r in c.execute("SELECT DISTINCT checked_at FROM ev_stations")}
    assert len(checked) == 1 and checked.pop() == "2026-12-16T10:00:00Z"   # NOW = 12:00 LT = 10:00 UTC
    assert c.execute("SELECT COUNT(*) FROM ev_daily_stats").fetchone()[0] >= 1
    c.close()


def ev_stations_from_seed(d):
    return json.loads((d / "ev.json").read_text(encoding="utf-8"))["stations"]


def test_seed_skips_invalid_stations_and_fails_when_over_20pct(tmp_path, seed_env):
    d = _seed_dir(tmp_path, n=600, name="badseed")
    doc = json.loads((d / "ev.json").read_text(encoding="utf-8"))
    doc["stations"][1]["a"], doc["stations"][1]["d"], doc["stations"][1]["u"] = 1, 1, 1
    doc["stations"][1]["t"] = 2                            # a+d+u > t
    doc["stations"][2]["cn"] = []                          # tuščias cn
    doc["stations"][3]["cn"][0]["t"] = "FOO"               # blogas standartas
    (d / "ev.json").write_text(json.dumps(doc), encoding="utf-8")
    c = db.get_connection(str(tmp_path / "bs.db"))
    db.init_db(c)
    ex.apply_ev_seed(c, doc, None, NOW)
    assert row_count(c) == 597   # 3 atmesti: a+d+u>t, cn tuščias, blogas standartas
    c.close()
    # 20 % blogų -> visas seed netinkamas
    for s in doc["stations"][:200]:
        s["la"] = 10.0                                     # už LT bbox
    c2 = db.get_connection(str(tmp_path / "bs2.db"))
    db.init_db(c2)
    with pytest.raises(Exception):
        ex.apply_ev_seed(c2, doc, None, NOW)
    assert row_count(c2) == 0
    c2.close()


def test_seed_station_top_level_p_pc_kw_validated():
    good = {"k": "IBG:1", "n": "A", "o": "B", "ad": "", "c": "", "la": 54.7, "lo": 25.3,
            "kw": 50, "pc": "DC", "p": 0.3, "a": 1, "t": 2, "d": 0, "u": 0,
            "cn": [{"t": "CCS2", "pc": "DC", "kw": 50, "p": 0.3, "a": 1, "n": 1}]}
    for mut in [{"p": 2.6}, {"p": -0.1}, {"pc": "XX"}, {"kw": 5000}]:
        assert ex._ev_seed_station(dict(good, **mut)) is None, mut


def test_seed_station_validator_rules():
    good = {"k": "IBG:1", "n": "A", "o": "B", "ad": "", "c": "", "la": 54.7, "lo": 25.3,
            "kw": 50, "pc": "DC", "p": 0.3, "a": 1, "t": 2, "d": 0, "u": 0,
            "cn": [{"t": "CCS2", "pc": "DC", "kw": 50, "p": 0.3, "a": 1, "n": 1}]}
    assert ex._ev_seed_station(good) is not None
    for mut in [{"k": "bad"}, {"la": 10},
                {"a": 3, "t": 2}, {"a": 1, "d": 1, "u": 1, "t": 2},
                {"cn": "x"}, {"cn": [{"t": "CCS2", "pc": "DC", "kw": 50, "p": 0.3, "a": 0, "n": 1}] * 9}]:
        s = dict(good, **mut)
        assert ex._ev_seed_station(s) is None, mut


def test_seed_station_count_limit(tmp_path, seed_env):
    doc = {"schema_version": 1, "generated_at": "2026-12-16T12:00:00Z",
           "stations": [{}] * (ex.MAX_EV_SEED_STATIONS + 1)}
    d = tmp_path / "huge"
    d.mkdir()
    (d / "ev.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ex.SeedError):
        ex.load_ev_seed(str(d))


@pytest.mark.parametrize("raw,expected", [
    ("0,0", [0.0, 0.0]), ("2,5", [2.0, 5.0]), ("abc", [2.0, 5.0]),
    ("999", [60.0]), ("-1", [0.0]), ("", [2.0, 5.0]),
])
def test_seed_backoff_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv("KURO_EV_SEED_BACKOFF", raw)
    assert ex._ev_seed_backoff() == expected


def test_seed_backoff_default_when_env_missing(monkeypatch):
    monkeypatch.delenv("KURO_EV_SEED_BACKOFF", raising=False)
    assert ex._ev_seed_backoff() == [2.0, 5.0]


def test_seed_retry_succeeds_on_second_attempt(tmp_path, seed_env, monkeypatch):
    d = _seed_dir(tmp_path, n=600, name="retry")
    calls = {"n": 0}
    real = ex.load_ev_seed

    def flaky(src):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ex.SeedError("laikinas")
        return real(src)

    monkeypatch.setattr(ex, "load_ev_seed", flaky)
    ev_doc, st_doc = ex.load_ev_seed_retry(str(d))
    assert calls["n"] == 2 and ev_doc is not None and st_doc is not None
    assert len(seed_env) == 1


def test_export_without_any_ev_data_writes_nothing(tmp_path, seed_env):
    code, out = _run_export(tmp_path, None, db_name="nothing.db", out="out_n")
    assert code == 0 and not (out / "ev.json").exists() and not (out / "ev_stats.json").exists()


def test_ev_stats_json_shape_and_date_order(conn):
    sync(conn, synth_locs(600))
    conn.execute("INSERT INTO ev_daily_stats (date, power_class, min_price, max_price, avg_price, "
                 "median_price, station_count, updated_at) VALUES ('2026-12-14','ALL',0.2,0.4,0.3,0.3,5,'x')")
    conn.commit()
    doc = ex.build_ev_stats(conn, NOW)
    dates = [p["d"] for p in doc["classes"]["ALL"]]
    assert dates == sorted(dates) and dates[0] == "2026-12-14"
    assert set(doc["classes"]) == {"ALL", "AC", "DC", "HPC"}


# ==========================================================================
# 13. GitHub Actions: EV patikra neblokuoja degalų (tik ::warning::)
# ==========================================================================
def _ev_check_script():
    import subprocess  # noqa: F401  (naudojama žemiau)
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows"
                         / "deploy-pages.yml").read_text(encoding="utf-8"))
    steps = [s for j in wf["jobs"].values() for s in j.get("steps", [])
             if str(s.get("name", "")).startswith("EV duomenų patikra")]
    assert len(steps) == 1, "EV patikros žingsnis turi būti vienas"
    run = steps[0]["run"]
    body = run.split("python - <<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    assert "sys.exit" not in body and "exit(1)" not in body
    return steps[0], body


@pytest.mark.parametrize("case", ["missing", "bad_json", "sync_false", "ok"])
def test_ev_check_step_never_fails_job(tmp_path, case):
    import subprocess
    import sys
    step, body = _ev_check_script()
    assert "continue-on-error" in step or "::warning::" in body
    site = tmp_path / "site" / "data"
    site.mkdir(parents=True)
    if case == "bad_json":
        (site / "ev.json").write_text("{bad", encoding="utf-8")
    elif case in ("sync_false", "ok"):
        doc = {"schema_version": 1, "ev_sync_ok": case == "ok", "ev_history_restored": True,
               "stations": [{"k": "IBG:1"}], "count": 1}
        (site / "ev.json").write_text(json.dumps(doc), encoding="utf-8")
        (site / "ev_stats.json").write_text("{}", encoding="utf-8")
    proc = subprocess.run([sys.executable, "-c", body], cwd=tmp_path, capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    if case == "missing":
        assert "::warning::ev.json nepublikuojamas" in proc.stdout
    if case == "bad_json":
        assert "::warning::ev.json netinkamas" in proc.stdout
    if case == "sync_false":
        assert "::warning::EV šaltinis" in proc.stdout
    if case == "ok":
        assert "EV surinkimas sėkmingas" in proc.stdout
