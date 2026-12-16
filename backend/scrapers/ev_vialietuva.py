"""Elektromobilių įkrovimo stotelės iš AB „Via Lietuva“ OCPI 2.3.0 (CC BY 4.0).

Šaltinis (viešas, be raktų):
    https://ev.vialietuva.lt/ocpi/2.3.0/tariffs      (~2000 tarifų, 1 užklausa)
    https://ev.vialietuva.lt/ocpi/2.3.0/locations    (puslapiuojama, X-Total-Count)

Kontraktas: žr. UZDUOTIS.md §1–§3 (kainos su PVM, galios klasės, užimtumas).
Svarbu:
  * Puslapiuojama TIK pagal `X-Total-Count` (offset += limit iki offset >= total):
    realiai viduryje būna tuščių puslapių (nepublikuotos lokacijos filtruojamos
    po LIMIT), todėl `len(data) < limit` ar „tušti puslapiai“ NĖRA pabaiga.
  * Sync atominis: bet kuri klaida -> DB nekeičiama, `sync_log` job='ev' status='error'.
  * Senos (nebematytos) stotelės trinamos tik po pilno sėkmingo sync
    (>= 70 % ankstesnio kiekio ir >= 500 stotelių).
  * Iš šaltinio nieko nevykdoma – tik duomenys; tekstai apkarpomi ir išvalomi.

CLI:
    PYTHONPATH=. .venv/bin/python -m backend.scrapers.ev_vialietuva
"""
from __future__ import annotations

import json
import logging
import math
import random
import re
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import httpx

from backend import database as db
from backend import maintenance
from backend.scrapers import http_util

log = logging.getLogger(__name__)

JOB = "ev"
BASE_URL = "https://ev.vialietuva.lt/ocpi/2.3.0"
TARIFFS_URL = f"{BASE_URL}/tariffs"
LOCATIONS_URL = f"{BASE_URL}/locations"
USER_AGENT = "KuroSargas/0.7 (+github)"
HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json",
           "Accept-Encoding": "gzip, deflate"}
LT_TZ = ZoneInfo("Europe/Vilnius")

PAGE_LIMIT = 500
PAGE_PAUSE_S = 0.5
MAX_PAGES = 30
MAX_TOTAL = 20000
REQUEST_TIMEOUT_S = 30.0
INNER_RETRIES = 1             # HTTP lygio pakartojimai (kartu su ENVELOPE_RETRIES – ribotas)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
ALLOWED_PREFIX = "https://ev.vialietuva.lt/"
ENVELOPE_RETRIES = 2         # papildomi bandymai, kai status_code != 1000 / ne list
MIN_STATIONS = 500            # mažiau -> klaida (nerašoma)
KEEP_RATIO = 0.7              # trinti nebematytas tik jei gauta >= 70 % ankstesnio kiekio
MIN_STATIONS_FOR_DELETE = 500
LAT_RANGE, LON_RANGE = (53.8, 56.5), (20.9, 26.9)
PRICE_MIN, PRICE_MAX = db.EV_PRICE_MIN, db.EV_PRICE_MAX   # statistikos ribos
P_MAX = 2.5

STD = {"IEC_62196_T2_COMBO": "CCS2", "IEC_62196_T2": "TYPE2", "CHADEMO": "CHADEMO"}
STD_BIT = {"CCS2": 1, "TYPE2": 2, "CHADEMO": 4, "OTHER": 8}
PC_BIT = {"AC": 1, "DC": 2, "HPC": 4}
PC_ORDER = {"HPC": 0, "DC": 1, "AC": 2}
AVAIL = {"AVAILABLE"}
BUSY = {"CHARGING", "BLOCKED", "RESERVED"}
DOWN = {"INOPERATIVE", "OUTOFORDER"}

OP_BY_PARTY = {
    "IBG": "Inbalance grid", "EVI": "Inbalance grid", "ELD": "Eldrive", "E85": "Enefit",
    "ETR": "Elektrum Drive", "008": "Eleport", "LLT": "Lidl", "ION": "IONITY",
    "NL1": "Neste", "SET": "Virši", "OLE": "Gelvybė", "IKR": "Įkrautas",
}
_LEGAL = re.compile(r"^\s*(UAB|AB|VšĮ|Uždaroji akcinė bendrovė)\s+|,?\s*(UAB|AB|VšĮ|"
                    r"Uždaroji akcinė bendrovė)\s*$|[„“\"”]", re.I)
_MUNI = re.compile(r"^(\S+) (miesto |rajono )?savivaldyb\S*.*$", re.I)
_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,8}:[0-9]{1,9}$")
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


class EvSyncError(Exception):
    """Sync nepavyko – DB nekeista."""


# --------------------------------------------------------------------------
# Tekstų / laiko pagalbinės
# --------------------------------------------------------------------------
def clean_text(v: Any, n: int) -> str:
    """Tekstas be valdymo simbolių, sutrauktais tarpais, apkarpytas iki n."""
    if not isinstance(v, str):
        return ""
    return " ".join(_CTRL.sub(" ", v).split())[:n].rstrip()   # įsk. bidi / zero-width


def _parse_dt(v: Any) -> Optional[datetime]:
    """ISO laikas -> UTC datetime. Be laiko juostos (Via Lietuva taip duoda) = Europe/Vilnius."""
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=LT_TZ)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


# --------------------------------------------------------------------------
# Tarifai -> kaina
# --------------------------------------------------------------------------
def _is_cents(x: float) -> bool:
    return abs(x * 100 - round(x * 100)) < 1e-6


def gross(price: Any, vat: Any, tax_included: Any) -> float:
    """Galutinė kaina su PVM (heuristika, žr. kontraktą §1)."""
    if isinstance(price, bool):
        raise ValueError("kaina")
    p = float(price)          # OverflowError (10**400) gaudoma kviečiančiojo
    v = float(vat) if vat not in (None, "") else 0.0
    if not (math.isfinite(p) and math.isfinite(v)) or abs(p) > 1e6 or not 0 <= v <= 100:
        raise ValueError("netinkamas skaičius")
    if v > 0 and (tax_included == "NO" or (tax_included is None and not _is_cents(p))):
        p *= 1 + v / 100
    if not math.isfinite(p):
        raise ValueError("ne baigtinis skaičius")
    return p


_DOW = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")


def _tmin(s: Any) -> int:
    h, m = str(s).split(":")[:2]
    return int(h) * 60 + int(m)


def _active(r: dict, now: datetime) -> bool:
    d = now.strftime("%Y-%m-%d")
    sd, ed = r.get("start_date"), r.get("end_date")
    if sd and d < sd:
        return False
    if ed and d > ed:
        return False
    dow = r.get("day_of_week")
    if dow and _DOW[now.weekday()] not in dow:
        return False
    st, et = r.get("start_time"), r.get("end_time")
    if st and et:
        a, b = _tmin(st), _tmin(et)
        n = now.hour * 60 + now.minute
        if b in (0, 1439):
            b = 1440
        if a < b:
            if not (a <= n < b):
                return False
        elif a > b:
            if not (n >= a or n < b):
                return False
    return True


def _fmt(x: float, nd: int = 2) -> str:
    return f"{x:.{nd}f}".replace(".", ",")


FEE_MAX_FLAT = 50.0        # € – didesnis pradžios mokestis laikomas netinkamu
FEE_MAX_PER_HOUR = 300.0   # € / val. (= 5 €/min) TIME / PARKING_TIME


def tariff_price(t: Any, now: datetime, bad: Optional[list] = None) -> Optional[dict]:
    """Tarifas -> {p, fee, fn, tod} arba None (kaina nenurodyta / ne EUR / nėra tarifo)."""
    if not isinstance(t, dict) or t.get("currency") != "EUR":
        return None
    ti = t.get("tax_included")
    today = now.strftime("%Y-%m-%d")
    energy: list[float] = []
    all_energy: set[float] = set()
    has_energy = False
    flat = time_ = park = 0.0
    grace = None
    elements = t.get("elements")
    if not isinstance(elements, list):
        return None
    for e in elements[:600]:
        try:
            r = e.get("restrictions") or {}
            if not isinstance(r, dict):
                r = {}
            if r.get("end_date") and str(r["end_date"]) < today:
                continue
            date_ok = _active({k: v for k, v in r.items()
                               if k in ("start_date", "end_date", "day_of_week")}, now)
            timed_ok = _active(r, now)
            comps = e.get("price_components")
            for c in comps if isinstance(comps, list) else []:
              try:
                g = gross(c["price"], c.get("vat"), ti)
                ty = c.get("type")
                if ty == "ENERGY":
                    has_energy = True
                    if date_ok and not (r.get("min_duration") or r.get("min_kwh")
                                        or r.get("min_power")):
                        all_energy.add(round(g, 3))
                        if timed_ok:
                            energy.append(g)
                elif ty == "FLAT":
                    if date_ok and timed_ok and 0.005 <= g <= FEE_MAX_FLAT:
                        flat = max(flat, g)
                elif ty == "TIME":
                    if date_ok and timed_ok and 0.005 <= g <= FEE_MAX_PER_HOUR:
                        time_ = max(time_, g)
                elif ty == "PARKING_TIME":
                    if g < 0.005:
                        md = r.get("max_duration")
                        if (isinstance(md, (int, float)) and not isinstance(md, bool)
                                and math.isfinite(md) and 0 < md <= 10 ** 7
                                and not r.get("min_duration")):
                            grace = max(grace or 0, int(md))
                    elif date_ok and timed_ok and g <= FEE_MAX_PER_HOUR:
                        park = max(park, g)
              except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
                if bad is not None:
                    bad.append(1)   # sugadintas komponentas – praleidžiamas
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
            if bad is not None:
                bad.append(1)   # sugadintas elementas – praleidžiamas
    if not has_energy:
        return None
    p = round(min(energy), 3) if energy else None
    if p is not None and not (0 <= p <= P_MAX):
        p = None
    notes = []
    if flat >= 0.005:
        notes.append(f"+{_fmt(flat)} € pradžios mokestis")
    if time_ >= 0.005:
        notes.append(f"+{_fmt(time_ / 60, 2 if time_ / 60 >= 0.01 else 3)} €/min įkrovimo laikas")
    if park >= 0.005:
        s = f"+{_fmt(park / 60, 2 if park / 60 >= 0.01 else 3)} €/min stovėjimas"
        if grace:
            s += f" po {grace // 3600} val." if grace % 3600 == 0 else f" po {grace // 60} min"
        notes.append(s)
    fn = "; ".join(notes)[:120] or None
    return {"p": p, "fee": 1 if fn else 0, "fn": fn, "tod": 1 if len(all_energy) > 1 else 0}


# --------------------------------------------------------------------------
# Operatorius, galios klasė
# --------------------------------------------------------------------------
def operator_name(loc: dict) -> str:
    party = clean_text(loc.get("party_id"), 8)
    own = clean_text((loc.get("owner") or {}).get("name") if isinstance(loc.get("owner"), dict) else "", 120)
    op = clean_text((loc.get("operator") or {}).get("name") if isinstance(loc.get("operator"), dict) else "", 120)
    if party == "IGN" and own == "Ignitis ON":
        return "Ignitis ON"
    if party in OP_BY_PARTY:
        return OP_BY_PARTY[party]
    n = _LEGAL.sub("", own or op).strip(" ,")
    n = " ".join(n.split())
    n = _MUNI.sub(r"\1 sav.", n)
    return n[:40] or "Kita"


def power_class(power_type: Any, kw: float) -> str:
    if str(power_type or "").upper().startswith("AC"):
        return "AC"
    return "HPC" if kw >= 150 else "DC"


# --------------------------------------------------------------------------
# Lokacijos -> stotelės
# --------------------------------------------------------------------------
def summarize_cn(cn: list[dict]) -> dict[str, Any]:
    """Jungčių grupės -> stotelės suvestiniai laukai (naudoja sync ir seed atkūrimas)."""
    def mn(sel: Callable[[dict], bool]) -> Optional[float]:
        vals = [c["p"] for c in cn if sel(c) and c["p"] is not None]
        return min(vals) if vals else None

    pcs = {c["pc"] for c in cn}
    kws = [c["kw"] for c in cn if c["kw"]]
    fee_groups = [c for c in cn if c.get("fee") and c["p"] is not None]
    cheapest = min(fee_groups, key=lambda c: c["p"]) if fee_groups else None
    return {
        "max_kw": max(kws) if kws else None,
        "pc": "HPC" if "HPC" in pcs else "DC" if "DC" in pcs else "AC",
        "pc_mask": sum(PC_BIT[p] for p in pcs),
        "conn_mask": sum(STD_BIT[s] for s in {c["t"] for c in cn}),
        "p": mn(lambda c: True),
        "p_ac": mn(lambda c: c["pc"] == "AC"),
        "p_dc": mn(lambda c: c["pc"] in ("DC", "HPC")),
        "p_hpc": mn(lambda c: c["pc"] == "HPC"),
        "fee": 1 if cheapest else 0,
        "fn": cheapest.get("fn") if cheapest else None,
    }


def build_stations(locs: list, tariffs: list, now: datetime,
                   fallback_ts: Optional[str] = None) -> list[dict]:
    """Žali OCPI duomenys -> stotelių sąrašas (dict'ai, paruošti rašymui į DB / eksportui)."""
    tdict: dict[str, dict] = {}
    for t in tariffs:
        if isinstance(t, dict) and isinstance(t.get("id"), (str, int)):
            tdict[str(t["id"])] = t
    tcache: dict[str, Optional[dict]] = {}
    bad: list[int] = []   # praleistų blogų įrašų skaitiklis

    def price_of(tid: Any) -> Optional[dict]:
        if tid is None:
            return None
        tid = str(tid)
        if tid not in tcache:
            tcache[tid] = tariff_price(tdict.get(tid), now, bad)
        return tcache[tid]

    out: list[dict] = []
    seen: set[str] = set()

    def one(loc: Any) -> Optional[dict]:
        if not isinstance(loc, dict) or loc.get("publish") is False:
            return None
        party = loc.get("party_id")
        if not isinstance(party, str):
            return None
        lid = loc.get("id")
        if isinstance(lid, bool) or not isinstance(lid, int) or lid < 0:
            return None
        key = f"{party}:{lid}"
        if not _KEY_RE.match(key) or key in seen:   # party_id >8 simb. – praleidžiama, ne kerpama
            return None
        coords = loc.get("coordinates") if isinstance(loc.get("coordinates"), dict) else {}
        lat, lon = _num(coords.get("latitude")), _num(coords.get("longitude"))
        if lat is None or lon is None:
            return None
        if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]):
            return None

        groups: dict[tuple, dict] = {}
        evse_state: dict[Any, str] = {}
        latest_ts: Optional[datetime] = None
        evses = loc.get("evses")
        for idx, e in enumerate(evses if isinstance(evses, list) else []):
          try:
            if not isinstance(e, dict):
                continue
            status = e.get("status")
            status = status if isinstance(status, str) else None
            raw_conns = e.get("connectors")
            conns = [c for c in (raw_conns if isinstance(raw_conns, list) else [])
                     if isinstance(c, dict)]
            if status == "REMOVED" or not conns:
                continue
            uid = e.get("uid")
            if isinstance(uid, bool) or not isinstance(uid, (int, str)):
                uid = f"#{idx}"
            if uid in evse_state:
                continue
            evse_state[uid] = ("a" if status in AVAIL else "b" if status in BUSY
                               else "d" if status in DOWN else "u")
            ts = _parse_dt(e.get("last_updated"))
            if ts is not None and ts <= now + timedelta(hours=1) \
                    and (latest_ts is None or ts > latest_ts):
                latest_ts = ts
            for c in conns:
              try:
                std_raw = c.get("standard")
                std = STD.get(std_raw, "OTHER") if isinstance(std_raw, str) else "OTHER"
                kw = (_num(c.get("max_electric_power")) or 0.0) / 1000.0
                if not (0 <= kw <= 1000):
                    kw = 0.0
                pc = power_class(c.get("power_type"), kw)
                tids = c.get("tariff_ids")
                tid = tids[0] if isinstance(tids, list) and tids else None
                if tid is not None and (isinstance(tid, bool) or not isinstance(tid, (str, int))):
                    tid = None
                tp = price_of(tid)
                g = groups.setdefault((std, pc), {"t": std, "pc": pc, "kw": 0.0, "p": None,
                                                  "fee": 0, "fn": None, "tod": 0,
                                                  "e": set(), "a": set()})
                g["kw"] = max(g["kw"], kw)
                if tp and tp["p"] is not None and (g["p"] is None or tp["p"] < g["p"]):
                    g["p"], g["fee"], g["fn"], g["tod"] = tp["p"], tp["fee"], tp["fn"], tp["tod"]
                g["e"].add(uid)
                if evse_state[uid] == "a":
                    g["a"].add(uid)
              except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
                bad.append(1)   # blogas jungties įrašas – praleidžiamas
          except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
            bad.append(1)       # blogas EVSE įrašas – praleidžiamas
        if not groups:
            return None

        cn = []
        for g in sorted(groups.values(), key=lambda g: (PC_ORDER[g["pc"]], g["t"])):
            d: dict[str, Any] = {"t": g["t"], "pc": g["pc"],
                                 "kw": int(round(g["kw"])) if g["kw"] > 0 else None, "p": g["p"]}
            if g["fee"]:
                d["fee"] = 1
                d["fn"] = g["fn"]
            if g["tod"]:
                d["tod"] = 1
            d["a"], d["n"] = len(g["a"]), len(g["e"])
            cn.append(d)

        states = list(evse_state.values())
        ts_iso = _iso(latest_ts) if latest_ts else fallback_ts
        st = {
            "key": key,
            "name": clean_text(loc.get("name"), 80) or key,
            "operator": operator_name(loc),
            "address": clean_text(loc.get("address"), 80),
            "city": clean_text(loc.get("city"), 40),
            "lat": round(lat, 5), "lon": round(lon, 5),
            "cn": cn,
            "a": states.count("a"), "t": len(states),
            "d": states.count("d"), "u": states.count("u"),
            "ts": ts_iso,
        }
        st.update(summarize_cn(cn))
        return st

    for loc in locs:
        try:
            st = one(loc)
        except Exception as exc:  # noqa: BLE001 – blogas įrašas nenuverčia viso sync
            bad.append(1)
            log.debug("EV lokacija praleista: %s", exc)
            continue
        if st is not None:
            seen.add(st["key"])
            out.append(st)
    if bad:
        log.warning("EV: praleista blogų įrašų (tarifų/elementų/EVSE/jungčių/lokacijų): %d", len(bad))
    return out


# --------------------------------------------------------------------------
# Statistika
# --------------------------------------------------------------------------
def compute_stats(stations: list[dict], now_iso: str) -> dict[str, dict]:
    """{klasė: {min_price, ..., station_count}}; tik 0.05 <= p <= 2.50."""
    sel = {"ALL": "p", "AC": "p_ac", "DC": "p_dc", "HPC": "p_hpc"}
    out: dict[str, dict] = {}
    for cls, field in sel.items():
        rows = sorted(((s[field], s["key"], s) for s in stations
                       if s[field] is not None and PRICE_MIN <= s[field] <= PRICE_MAX),
                      key=lambda x: (x[0], x[1]))
        if not rows:
            continue
        prices = [r[0] for r in rows]
        lo, hi = rows[0][2], rows[-1][2]
        out[cls] = {
            "min_price": round(prices[0], 3), "max_price": round(prices[-1], 3),
            "avg_price": round(sum(prices) / len(prices), 3),
            "median_price": round(statistics.median(prices), 3),
            "min_operator": lo["operator"] or None, "min_city": lo["city"] or None,
            "max_operator": hi["operator"] or None, "max_city": hi["city"] or None,
            "station_count": len(prices), "updated_at": now_iso,
        }
    return out


# --------------------------------------------------------------------------
# Tinklas
# --------------------------------------------------------------------------
def _url_allowed(url: str) -> bool:
    """Galutinis URL (po peradresavimų) – tik https://ev.vialietuva.lt/."""
    return isinstance(url, str) and url.startswith(ALLOWED_PREFIX)


def _envelope(client: httpx.Client, url: str, params: Optional[dict]) -> tuple[list, Any, Any]:
    """GET -> (data list, antraštės, envelope timestamp). status_code != 1000 -> retry, paskui klaida."""
    last: Optional[Exception] = None
    for attempt in range(ENVELOPE_RETRIES + 1):
        try:
            doc, hdrs = http_util.fetch_json_ex(
                url, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT_S,
                retries=INNER_RETRIES, client=client, max_bytes=MAX_RESPONSE_BYTES,
                url_check=_url_allowed)
            if isinstance(doc, dict) and doc.get("status_code") == 1000 \
                    and isinstance(doc.get("data"), list):
                return doc["data"], hdrs, doc.get("timestamp")
            last = EvSyncError(f"Netinkamas OCPI atsakymas (status_code="
                               f"{doc.get('status_code') if isinstance(doc, dict) else '?'})")
        except http_util.HttpError as exc:
            last = exc
            if not exc.retryable:      # kita 4xx / per didelis – iškart (retry jau buvo viduje)
                break
        if attempt < ENVELOPE_RETRIES:
            http_util._sleep(http_util.backoff_delay(attempt))
    raise EvSyncError(f"{url}: {last}") from None


def _total_count(hdrs: Any) -> Optional[int]:
    try:
        v = hdrs.get("X-Total-Count") if hdrs is not None else None
        n = int(str(v).strip())
    except (TypeError, ValueError, AttributeError):
        return None
    return n if n >= 0 else None


def fetch_all(client: Optional[httpx.Client] = None) -> tuple[list, list, Optional[str]]:
    """(locations, tariffs, envelope timestamp pirmo /locations puslapio)."""
    own = client is None
    if own:
        client = httpx.Client(timeout=REQUEST_TIMEOUT_S, follow_redirects=True)
    try:
        tariffs, _, _ = _envelope(client, TARIFFS_URL, None)
        locs: list = []
        offset, pages, total, empty_streak = 0, 0, None, 0
        max_pages = MAX_PAGES
        first_ts = None
        finished = False
        while pages < max_pages:
            http_util._sleep(PAGE_PAUSE_S + random.uniform(0, 0.1))
            data, hdrs, ts = _envelope(client, LOCATIONS_URL,
                                       {"offset": offset, "limit": PAGE_LIMIT})
            first_ts = first_ts or ts
            tc = _total_count(hdrs)
            if tc is not None:
                total = max(total or 0, tc)
                if total > MAX_TOTAL:
                    raise EvSyncError(f"X-Total-Count per didelis: {total}")
                max_pages = min(math.ceil(total / PAGE_LIMIT) + 2, MAX_PAGES)
            locs.extend(data)
            pages += 1
            offset += PAGE_LIMIT
            if total is not None:
                if offset >= total:
                    finished = True
                    break
            else:   # X-Total-Count nėra: iki 6 tuščių iš eilės arba MAX_PAGES
                empty_streak = empty_streak + 1 if not data else 0
                if empty_streak >= 6:
                    finished = True
                    break
        if not finished:
            raise EvSyncError("Viršyta puslapių riba (MAX_PAGES), nepasiekta pabaiga – "
                              "duomenys galėjo būti nukirpti")
        return locs, tariffs, first_ts if isinstance(first_ts, str) else None
    finally:
        if own:
            client.close()


# --------------------------------------------------------------------------
# DB
# --------------------------------------------------------------------------
_UPSERT_SQL = """INSERT INTO ev_stations (
        ev_key, name, operator, address, city, lat, lon, max_kw, power_class,
        pc_mask, conn_mask, connectors_json, min_price_kwh, min_ac_price, min_dc_price,
        min_hpc_price, has_extra_fee, fee_note, available_count, total_count,
        down_count, unknown_count, updated_at_source, checked_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(ev_key) DO UPDATE SET
        name = excluded.name, operator = excluded.operator, address = excluded.address,
        city = excluded.city, lat = excluded.lat, lon = excluded.lon,
        max_kw = excluded.max_kw, power_class = excluded.power_class,
        pc_mask = excluded.pc_mask, conn_mask = excluded.conn_mask,
        connectors_json = excluded.connectors_json, min_price_kwh = excluded.min_price_kwh,
        min_ac_price = excluded.min_ac_price, min_dc_price = excluded.min_dc_price,
        min_hpc_price = excluded.min_hpc_price, has_extra_fee = excluded.has_extra_fee,
        fee_note = excluded.fee_note, available_count = excluded.available_count,
        total_count = excluded.total_count, down_count = excluded.down_count,
        unknown_count = excluded.unknown_count,
        updated_at_source = excluded.updated_at_source, checked_at = excluded.checked_at"""


def dumps_cn(cn: list) -> str:
    return json.dumps(cn, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def station_params(s: dict, checked_at: str) -> tuple:
    return (s["key"], s["name"], s["operator"], s["address"] or None, s["city"] or None,
            s["lat"], s["lon"], s["max_kw"], s["pc"], s["pc_mask"], s["conn_mask"],
            dumps_cn(s["cn"]), s["p"], s["p_ac"], s["p_dc"], s["p_hpc"], s["fee"],
            s["fn"], s["a"], s["t"], s["d"], s["u"], s["ts"], checked_at)


def write_stations(conn: sqlite3.Connection, stations: list[dict], now_iso: str,
                   stats_day: str, min_for_delete: int = MIN_STATIONS_FOR_DELETE) -> tuple[int, bool]:
    """Viena transakcija: upsert + (jei saugu) senų trynimas + dienos statistika.

    Grąžina (ištrinta, trynimas_praleistas). Klaida -> rollback ir exception.
    """
    prev = conn.execute("SELECT COUNT(*) FROM ev_stations").fetchone()[0]
    deleted, skipped = 0, False
    try:
        conn.executemany(_UPSERT_SQL, [station_params(s, now_iso) for s in stations])
        if prev:
            if len(stations) >= KEEP_RATIO * prev and len(stations) >= min_for_delete:
                deleted = maintenance.delete_stale_ev_stations(conn, now_iso, commit=False)
            else:
                skipped = True
        for cls, item in compute_stats(stations, now_iso).items():
            db.upsert_ev_daily_stat(conn, stats_day, cls, item)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return deleted, skipped


# --------------------------------------------------------------------------
# Sync
# --------------------------------------------------------------------------
def sync_ev(conn: sqlite3.Connection, now: Optional[datetime] = None,
            client: Optional[httpx.Client] = None, min_stations: int = MIN_STATIONS,
            fetcher: Optional[Callable[[], tuple]] = None) -> dict[str, Any]:
    """Pilnas EV sync. Niekada nekelia išimčių; klaida -> {'status': 'error', ...}, DB nekeista."""
    started = db.utcnow_iso()
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_local = now_dt.astimezone(LT_TZ)
    try:
        locs, tariffs, env_ts = fetcher() if fetcher else fetch_all(client)
        env_dt = _parse_dt(env_ts)
        stations = build_stations(locs, tariffs, now_local,
                                  fallback_ts=_iso(env_dt) if env_dt else started)
        if len(stations) < min_stations:
            raise EvSyncError(f"Per mažai stotelių: {len(stations)} < {min_stations}")
        now_iso = _iso(now_dt)
        deleted, skipped = write_stations(conn, stations, now_iso, db.local_date_str(now_dt),
                                          min_for_delete=MIN_STATIONS_FOR_DELETE)
        priced = sum(1 for s in stations if s["p"] is not None)
        status = "partial" if skipped else "ok"
        msg = f"ištrinta {deleted}" + ("; trynimas praleistas (mažai stotelių)" if skipped else "")
        db.safe_log_sync(conn, JOB, "LT", started, status, len(stations), priced, msg)
        log.info("EV sync %s: %d stotelių, %d su kaina, ištrinta %d", status,
                 len(stations), priced, deleted)
        return {"status": status, "stations": len(stations), "priced": priced,
                "deleted": deleted}
    except Exception as exc:  # noqa: BLE001 – EV niekada neturi nutraukti degalų
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        log.error("EV sync nepavyko: %s", exc)
        db.safe_log_sync(conn, JOB, "LT", started, "error", 0, 0, f"{type(exc).__name__}: {exc}"[:500])
        return {"status": "error", "error": str(exc)[:300]}


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    conn = db.get_connection()
    db.init_db(conn)
    res = sync_ev(conn)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
