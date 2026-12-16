"""Kuro Sargas – UI E2E patikra per Chrome DevTools Protocol (be Playwright/Puppeteer).

Nėra įtraukta į numatytąjį `pytest` rinkinį (failo vardas neatitinka test_*.py).
Paleidimas:
    .venv/bin/python tests/e2e_ui.py [--db KELIAS] [--port 8767] [--keep-server]

Ką daro:
  1. Paleidžia uvicorn (DISABLE_SCHEDULER=1) su realia DB (numatyta: KURO_E2E_DB arba
     scratchpad api.db) 127.0.0.1:PORT;
  2. Paleidžia VIENĄ headless Chrome (--remote-debugging-port) ir abiems mobiliems
     ekranams (360×800, 412×915) tikrina:
     - kiekvienas skirtukas atsidaro be JS klaidų (Runtime.exceptionThrown / console.error);
     - nėra horizontalaus scroll (scrollWidth ≤ innerWidth);
     - matomame tekste nėra null / undefined / NaN;
     - bottom nav mygtukai ≥ 48×48 px;
     - paspaudus kortelę atsidaro detalus langas su Waze / Google Maps nuorodomis (spec. URL);
     - ★ išsaugo localStorage, „Mano degalinės“ rodo degalinę;
     - kuro pasirinkimas išlieka perkrovus puslapį;
     - offline (Network.emulateNetworkConditions) – rodomi išsaugoti duomenys.
  3. Uždaro tik savo Chrome ir uvicorn procesus.
Išėjimo kodas 0 – viskas praėjo, 1 – yra klaidų.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = os.environ.get("KURO_E2E_DB", "/tmp/claude-1000/s/981833013235/scratchpad/api.db")
VIEWPORTS = [(360, 800), (412, 915)]
VILNIUS = "lat=54.6872&lon=25.2797&label=Vilnius"
TABS = ["nearby", "map", "cheapest", "favorites"]
WAZE_RX = r"^https://waze\.com/ul\?ll=-?\d+\.\d+,-?\d+\.\d+&navigate=yes$"
GMAPS_RX = r"^https://www\.google\.com/maps/dir/\?api=1&destination=-?\d+\.\d+,-?\d+\.\d+$"

RESULTS: list[tuple[str, bool, str]] = []
XFAILS: list[tuple[str, str]] = []
STATS_PAST_DAYS = 9          # sintetinės praėjusių dienų daily_stats eilutės (95 ir D) testinėje DB kopijoje


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(("  PASS " if ok else "  FAIL ") + name + (f" – {detail}" if detail and not ok else ""))
    return ok


def xcheck(name: str, ok: bool, reason: str, detail: str = "") -> bool:
    """Žinoma klaida (strict xfail): nepavykus – XFAIL (ne klaida), netikėtai praėjus – FAIL (XPASS)."""
    if ok:
        RESULTS.append((f"XPASS {name}", False, f"žinoma klaida nebeatsikartoja – pašalinkite xfail ({reason})"))
        print(f"  FAIL XPASS {name} – pašalinkite xfail")
        return False
    XFAILS.append((name, f"{reason} | {detail}"))
    print(f"  XFAIL {name} – {reason}" + (f" ({detail})" if detail else ""))
    return True


def prepare_db_copy(src: str, dst: str, past_days: int = STATS_PAST_DAYS) -> dict:
    """Nukopijuoja realią DB (originalas nekeičiamas) ir papildo kopiją kelių dienų daily_stats:
    šiandiena – tikra record_daily_stats() suvestinė, praėjusios dienos (tik 95 ir D) – sintetinės.
    LPG lieka tik su šiandiena (tikrinama „mažiau nei 2 dienos“ būsena)."""
    import sqlite3
    from datetime import datetime, timedelta, timezone

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend import database as kdb

    # Saugi kopija per sqlite backup (įskaitant WAL), originalas atidaromas tik skaitymui.
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    s.backup(d)
    s.close()
    d.close()
    conn = kdb.get_connection(dst)
    try:
        kdb.init_db(conn)
        now = datetime.now(timezone.utc)
        snap = kdb.record_daily_stats(conn, now=now)
        today = kdb.local_date_str(now)
        info = {"today": today, "fuels": {}}
        for fuel in ("95", "D"):
            base = snap.get(fuel) or {"min_price": 1.45, "max_price": 1.75, "avg_price": 1.6, "median_price": 1.6,
                                      "min_station_name": "Testinė", "min_city": "Vilnius",
                                      "max_station_name": "Testinė", "max_city": "Kaunas", "station_count": 100}
            for i in range(1, past_days + 1):
                day = kdb.local_date_str(now - timedelta(days=i))
                k = ((i * 7) % 5 - 2) / 100.0          # -0.02 … +0.02
                lo = round(base["min_price"] + k, 3)
                hi = round(base["max_price"] + k / 2 + 0.01, 3)
                avg = round((lo + hi) / 2, 3)
                conn.execute(
                    "INSERT OR IGNORE INTO daily_stats (date, fuel, min_price, max_price, avg_price, median_price, "
                    "min_station_name, min_city, max_station_name, max_city, station_count, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (day, fuel, lo, hi, avg, avg, base["min_station_name"], base["min_city"],
                     base["max_station_name"], base["max_city"], base["station_count"], day + "T10:00:00Z"))
        conn.commit()
        for fuel, n in conn.execute("SELECT fuel, COUNT(*) FROM daily_stats GROUP BY fuel"):
            info["fuels"][fuel] = n
        info["today_fuels"] = sorted(snap)
        return info
    finally:
        conn.close()


def wait_http(url: str, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"{url} nepasiekiamas per {timeout} s")


class Tab:
    """Vienas CDP taikinys (naršyklės skirtukas) su fone renkamais įvykiais."""

    def __init__(self, ws):
        self.ws = ws
        self.mid = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.errors: list[str] = []
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self.pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                    continue
                m, p = msg.get("method"), msg.get("params", {})
                if m == "Runtime.exceptionThrown":
                    d = p.get("exceptionDetails", {})
                    self.errors.append("EXC " + str(d.get("exception", {}).get("description") or d.get("text"))[:300])
                elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                    self.errors.append("CONSOLE " + " ".join(str(a.get("value", a.get("description"))) for a in p.get("args", []))[:300])
                elif m == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
                    e = p["entry"]
                    self.errors.append(f"LOG[{e.get('source')}] {e.get('text', '')[:200]} {e.get('url', '')[:120]}")
        except websockets.ConnectionClosed:
            pass

    async def call(self, method: str, params: dict | None = None, timeout: float = 30):
        self.mid += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.mid] = fut
        await self.ws.send(json.dumps({"id": self.mid, "method": method, "params": params or {}}))
        msg = await asyncio.wait_for(fut, timeout)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    async def js(self, expr: str, timeout: float = 30):
        r = await self.call("Runtime.evaluate", {"expression": expr, "awaitPromise": True,
                                                 "returnByValue": True}, timeout)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            raise RuntimeError("JS: " + str(d.get("exception", {}).get("description") or d.get("text"))[:300])
        return r.get("result", {}).get("value")

    async def wait_for(self, expr: str, timeout: float = 15.0, step: float = 0.25):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                last = await self.js(expr)
                if last:
                    return last
            except RuntimeError:
                pass
            await asyncio.sleep(step)
        return last

    async def goto(self, url: str):
        await self.call("Page.navigate", {"url": url})
        await self.wait_for("document.readyState === 'complete' && !!window.KS && !!KS.app", 20)

    async def reload(self):
        await self.call("Page.reload", {"ignoreCache": True})
        await asyncio.sleep(0.5)
        await self.wait_for("document.readyState === 'complete' && !!window.KS && !!KS.app", 20)

    def take_errors(self, ignore_network: bool = False) -> list[str]:
        out = self.errors
        self.errors = []
        if ignore_network:
            # offline režime tikėtini „Failed to load resource / ERR_INTERNET_DISCONNECTED“
            out = [e for e in out if not e.startswith("LOG[network]")
                   and "ERR_INTERNET_DISCONNECTED" not in e and "Failed to fetch" not in e]
        return out

    async def close(self):
        self.reader.cancel()
        await self.ws.close()


# --------------------------------------------------------------- JS ištraukos
JS_LAYOUT = """(() => {
  const de = document.documentElement;
  const wide = [...document.body.querySelectorAll('*')].filter((e) => {
    if (e.offsetParent === null || e.closest('.leaflet-container') || e.closest('.chips-scroll') || e.closest('.seg')) return false;
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.right > window.innerWidth + 1;
  }).slice(0, 5).map((e) => e.tagName.toLowerCase() + '.' + String(e.className).trim().replace(/\\s+/g, '.'));
  const txt = document.body.innerText;
  const bad = (txt.match(/[^\\n]{0,30}\\b(null|undefined|NaN)\\b[^\\n]{0,30}/g) || []).slice(0, 5);
  const navs = [...document.querySelectorAll('.bottom-nav .nav-btn')].map((b) => {
    const r = b.getBoundingClientRect();
    return { tab: b.dataset.tab, w: Math.round(r.width), h: Math.round(r.height) };
  });
  return { sw: de.scrollWidth, iw: window.innerWidth, bsw: document.body.scrollWidth, wide, bad, navs };
})()"""

JS_TAB_STATE = """((tab) => {
  const panel = document.getElementById('panel-' + tab);
  return { visible: !!panel && !panel.hidden, cards: panel ? panel.querySelectorAll('.card:not(.skeleton)').length : 0,
           skeleton: panel ? panel.querySelectorAll('.card.skeleton').length : 0,
           states: panel ? [...panel.querySelectorAll('.state-box .state-title')].map((e) => e.textContent) : [],
           current: (document.querySelector('.nav-btn[aria-current=page]') || {}).dataset?.tab };
})"""


async def tab_ready(t: Tab, tab: str) -> dict:
    """Laukia, kol skirtukas baigs krauti (nėra skeleton, yra kortelės arba būsenos dėžutė)."""
    if tab == "map":
        await t.wait_for("document.querySelectorAll('#map .leaflet-marker-icon, #map .pm').length > 0 "
                         "|| !document.getElementById('map-hint').hidden", 20)
        await asyncio.sleep(1.0)
        return await t.js("""({ visible: !document.getElementById('panel-map').hidden,
                                markers: document.querySelectorAll('#map .leaflet-marker-icon').length,
                                hint: document.getElementById('map-hint').hidden ? '' : document.getElementById('map-hint').textContent })""")
    expr = f"(({JS_TAB_STATE})('{tab}'))"
    await t.wait_for(f"(() => {{ const s = {expr}; return s.visible && s.skeleton === 0 && (s.cards > 0 || s.states.length > 0); }})()", 20)
    await asyncio.sleep(0.3)
    return await t.js(expr)


async def check_layout(t: Tab, label: str, nav: bool = True):
    m = await t.js(JS_LAYOUT)
    check(f"{label}: nėra horizontalaus scroll / už ekrano nukirpto turinio", m["sw"] <= m["iw"] and m["bsw"] <= m["iw"] and not m["wide"],
          f"scrollWidth={m['sw']} body={m['bsw']} innerWidth={m['iw']} plačiausi={m['wide']}")
    check(f"{label}: tekste nėra null/undefined/NaN", not m["bad"], f"{m['bad']}")
    if nav:
        small = [n for n in m["navs"] if n["w"] < 48 or n["h"] < 48]
        check(f"{label}: 4 bottom nav mygtukai ≥48×48", len(m["navs"]) == 4 and not small, f"{m['navs']}")


def no_errors(t: Tab, label: str, ignore_network: bool = False):
    errs = t.take_errors(ignore_network)
    check(f"{label}: be JS klaidų", not errs, "; ".join(errs[:5]))


# ------------------------------------------- 6 etapas: 98 opcija ir LT statistika
JS_SHEET_FUELS = """(() => { const b = document.getElementById('sheet-body');
    return { tags: [...b.querySelectorAll('.pt-row .fuel-tag')].map((e) => e.textContent),
             empty: [...b.querySelectorAll('.pt-row')].map((r) => r.classList.contains('empty')),
             chart: !!b.querySelector('.chart-box svg, .chart-box canvas'),
             note: (b.querySelector('.chart-box') || {}).textContent || '' }; })()"""


def sheet_fuels_ok(sheet: dict, show98: bool) -> bool:
    tags = sheet["tags"]
    if show98:
        return tags == ["95", "98", "D", "LPG"]
    if "98" in tags:   # be opcijos 98 eilutė leidžiama tik jei degalinė realiai turi 98 kainą
        return tags == ["95", "98", "D", "LPG"] and not sheet["empty"][1]
    return tags == ["95", "D", "LPG"]


JS_FUEL_SEGS = """(() => { const o = {};
  for (const id of ['fuel-seg', 'map-fuel-seg', 'cheap-fuel-seg', 'fav-fuel-seg']) {
    o[id] = [...document.querySelectorAll('#' + id + ' .seg-btn')].map((b) => b.dataset.value); }
  o.ls = localStorage.getItem('ks.show98');
  o.checked = (document.querySelector('#fuel-seg [aria-checked=true]') || {}).dataset?.value || null;
  return o; })()"""

JS_LT_STATS = """(() => {
  const box = document.getElementById('lt-stats');
  if (!box) return { exists: false };
  const iw = window.innerWidth;
  const r = (e) => { const b = e.getBoundingClientRect(); return { l: Math.round(b.left), r: Math.round(b.right), w: Math.round(b.width), h: Math.round(b.height) }; };
  const kpis = [...box.querySelectorAll('.stats-kpi')].map((k) => ({
    label: (k.querySelector('.kpi-label') || {}).textContent || '', val: (k.querySelector('.kpi-val') || {}).textContent || '',
    meta: (k.querySelector('.kpi-meta') || {}).textContent || '', rect: r(k),
    valClipped: (() => { const v = k.querySelector('.kpi-val'); return !v || v.scrollWidth > v.clientWidth + 1; })() }));
  const btns = [...box.querySelectorAll('.stats-days .seg-btn')].map((b) => ({ t: b.textContent, v: b.dataset.value,
    on: b.getAttribute('aria-checked') === 'true', rect: r(b), clipped: b.scrollWidth > b.clientWidth + 1 }));
  const svg = box.querySelector('svg.stats-chart');
  const paths = svg ? [...svg.querySelectorAll('path')].map((p) => p.getAttribute('d') || '') : [];
  const card = r(box);
  return { exists: true, hidden: box.hidden, display: getComputedStyle(box).display, card, iw,
           title: (box.querySelector('.stats-title') || {}).textContent || '', sub: (box.querySelector('.stats-sub') || {}).textContent || '',
           kpis, btns, svg: !!svg, svgW: svg ? Math.round(svg.getBoundingClientRect().width) : 0,
           svgLines: svg ? ['stats-min', 'stats-avg', 'stats-max'].map((c) => !!svg.querySelector('path.' + c)) : [],
           paths, label: svg ? svg.getAttribute('aria-label') : '',
           legend: (box.querySelector('.st-lg-days') || {}).textContent || '', note: (box.querySelector('.stats-note') || {}).textContent || '',
           spread: (box.querySelector('.stats-spread') || {}).textContent || '',
           text: box.textContent, sw: box.scrollWidth, cw: box.clientWidth, inner: box.innerHTML.length,
           skeleton: !!box.querySelector('.sk') };
})()"""

PRICE_RX = r"^\d+,\d{2,3}\s?€"


async def lt_stats_ready(t: Tab, want_chart: bool | None = None) -> dict:
    cond = "(() => { const b = document.getElementById('lt-stats'); return b && (b.hidden || (!b.querySelector('.sk') && !!b.querySelector('.stats-kpis'))); })()"
    await t.wait_for(cond, 20)
    if want_chart:
        await t.wait_for("!!document.querySelector('#lt-stats svg.stats-chart')", 10)
    await asyncio.sleep(0.3)
    return await t.js(JS_LT_STATS)


def check_lt_stats(s: dict, label: str, fuel: str, chart: bool, days_n: int | None = None):
    import re
    ok_vis = s.get("exists") and not s["hidden"] and s["display"] != "none"
    check(f"{label}: #lt-stats kortelė matoma", ok_vis, f"{s}")
    if not ok_vis:
        return
    check(f"{label}: antraštė su kuro rūšimi ({fuel})", s["title"].startswith("Lietuvos statistika") and fuel in s["title"], s["title"])
    labels = [k["label"] for k in s["kpis"]]
    check(f"{label}: 3 KPI Žemiausia / Vidurkis / Aukščiausia", labels == ["Žemiausia", "Vidurkis", "Aukščiausia"], f"{labels}")
    vals = [k["val"] for k in s["kpis"]]
    check(f"{label}: KPI kainos suformatuotos (x,xxx €)", len(vals) == 3 and all(re.match(PRICE_RX, v) for v in vals), f"{vals}")
    nums = [float(re.sub(r"[^\d,]", "", v).replace(",", ".")) for v in vals if re.match(PRICE_RX, v)]
    check(f"{label}: min ≤ vidurkis ≤ max", len(nums) == 3 and nums[0] <= nums[1] <= nums[2], f"{nums}")
    check(f"{label}: KPI reikšmės nenukirptos", not any(k["valClipped"] for k in s["kpis"]), f"{s['kpis']}")
    cols_ok = all(k["rect"]["l"] >= 0 and k["rect"]["r"] <= s["iw"] for k in s["kpis"])
    same_row = len({k["rect"]["h"] for k in s["kpis"]}) >= 1 and len(s["kpis"]) == 3 and s["kpis"][0]["rect"]["r"] <= s["kpis"][1]["rect"]["l"] + 1
    check(f"{label}: 3 KPI stulpeliai telpa ekrane vienoje eilutėje", cols_ok and same_row, f"{[k['rect'] for k in s['kpis']]} iw={s['iw']}")
    check(f"{label}: kortelė be horizontalaus scroll ir telpa ekrane",
          s["sw"] <= s["cw"] + 1 and s["card"]["l"] >= 0 and s["card"]["r"] <= s["iw"], f"sw={s['sw']} cw={s['cw']} card={s['card']} iw={s['iw']}")
    bad = re.findall(r".{0,20}\b(?:null|undefined|NaN|Infinity)\b.{0,20}", s["text"] + " " + (s["label"] or ""))
    check(f"{label}: kortelėje nėra null/undefined/NaN", not bad, f"{bad[:3]}")
    btns = s["btns"]
    check(f"{label}: laikotarpio mygtukai 7 d. / 30 d. / 1 m. / Visi", [b["t"] for b in btns] == ["7 d.", "30 d.", "1 m.", "Visi"], f"{btns}")
    check(f"{label}: laikotarpio mygtukai telpa ekrane ir kortelėje",
          bool(btns) and all(b["rect"]["l"] >= s["card"]["l"] and b["rect"]["r"] <= min(s["card"]["r"], s["iw"]) for b in btns),
          f"{[b['rect'] for b in btns]} card={s['card']}")
    check(f"{label}: laikotarpio mygtukų tekstas nenukirptas (be …)", bool(btns) and not any(b["clipped"] for b in btns), f"{btns}")
    small = [b for b in btns if b["rect"]["w"] < 48 or b["rect"]["h"] < 48]
    check(f"{label}: laikotarpio mygtukai ≥48 px aukščio", bool(btns) and all(b["rect"]["h"] >= 48 for b in btns),
          f"{[(b['t'], b['rect']['w'], b['rect']['h']) for b in btns]}")
    check(f"{label}: laikotarpio mygtukai ≥48 px pločio", bool(btns) and not small,
          f"{[(b['t'], b['rect']['w'], b['rect']['h']) for b in btns]}")
    if chart:
        check(f"{label}: SVG grafikas su min / vid. / maks. linijomis", s["svg"] and all(s["svgLines"]), f"svg={s['svg']} {s['svgLines']} note={s['note']!r}")
        check(f"{label}: SVG kelių koordinatės baigtinės (be NaN)", s["svg"] and all(p and "NaN" not in p and "Infinity" not in p for p in s["paths"]), f"{[p[:60] for p in s['paths']]}")
        check(f"{label}: SVG neišeina už ekrano", 0 < s["svgW"] <= s["iw"], f"svgW={s['svgW']} iw={s['iw']}")
        if days_n is not None:
            check(f"{label}: legenda rodo dienų skaičių ({days_n})", s["legend"].startswith(str(days_n) + " "), repr(s["legend"]))
    else:
        check(f"{label}: < 2 dienų – vietoje grafiko paaiškinimas", not s["svg"] and "bent 2 dienas" in s["note"], f"svg={s['svg']} note={s['note']!r}")


async def scenario_98_and_stats(t: Tab, base: str, vp: str, mode: str, past_days: int = STATS_PAST_DAYS,
                                errors=None):
    """Bendras API ir statinio režimo scenarijus: 98 opcija (⚙) ir „Pigiausia LT“ statistikos kortelė."""
    errors = errors or no_errors
    L = f"[{vp}][{mode}]"
    await t.goto(base + "/")
    await t.js("localStorage.clear(); true")
    t.take_errors()

    # ---- numatytai kuro juostose tik 95 / D / LPG
    await t.goto(f"{base}/?{VILNIUS}&tab=nearby&theme=light")
    await tab_ready(t, "nearby")
    segs = await t.js(JS_FUEL_SEGS)
    check(f"{L} numatytai visose kuro juostose tik 95/D/LPG/EV (be 98)",
          all(segs[k] == ["95", "D", "LPG", "EV"] for k in ("fuel-seg", "map-fuel-seg", "cheap-fuel-seg", "fav-fuel-seg"))
          and segs["ls"] is None, f"{segs}")
    fuel_btns = await t.js("[...document.querySelectorAll('#fuel-seg .seg-btn')].map((b) => { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height), Math.round(r.right)]; })")
    check(f"{L} kuro mygtukai ≥48×48 ir telpa ekrane", all(w >= 48 and h >= 48 and r <= int(vp.split("x")[0]) for w, h, r in fuel_btns), f"{fuel_btns}")

    # ---- „Pigiausia LT“: statistikos kortelė (D – su ≥2 dienomis)
    await t.js("document.querySelector('.bottom-nav .nav-btn[data-tab=cheapest]').click(); true")
    await tab_ready(t, "cheapest")
    s = await lt_stats_ready(t, want_chart=True)
    check_lt_stats(s, f"{L} Pigiausia LT (D, 30 d.)", "D", chart=True, days_n=past_days + 1)
    check(f"{L} kortelė virš TOP sąrašo", await t.js(
        "(() => { const a = document.getElementById('lt-stats'), b = document.getElementById('cheapest-list'); "
        "return !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING); })()"))
    on30 = [b["t"] for b in s.get("btns", []) if b["on"]]
    check(f"{L} numatytas laikotarpis 30 d.", on30 == ["30 d."], f"{on30}")
    await check_layout(t, f"{L} Pigiausia LT su statistika")
    errors(t, f"{L} Pigiausia LT su statistika")

    # laikotarpis 7 d. -> 7 taškai, išlieka po perkrovimo
    await t.js("[...document.querySelectorAll('#lt-stats .stats-days .seg-btn')].find((b) => b.textContent === '7 d.').click(); true")
    await asyncio.sleep(0.3)
    s7 = await lt_stats_ready(t, want_chart=True)
    check(f"{L} 7 d. laikotarpis: 7 dienos ir pažymėtas 7 d.",
          s7.get("legend", "").startswith("7 ") and [b["t"] for b in s7.get("btns", []) if b["on"]] == ["7 d."], f"{s7.get('legend')!r} {s7.get('btns')}")
    await t.js("[...document.querySelectorAll('#lt-stats .stats-days .seg-btn')].find((b) => b.textContent === 'Visi').click(); true")
    await asyncio.sleep(0.3)
    sall = await lt_stats_ready(t, want_chart=True)
    check(f"{L} „Visi“: visos {past_days + 1} d.", sall.get("legend", "").startswith(f"{past_days + 1} "), repr(sall.get("legend")))
    # perkrovimas be ?tab= – atkuriamas paskutinis skirtukas (ks.tab) ir laikotarpis (ks.statsDays)
    await t.goto(f"{base}/?{VILNIUS}")
    await tab_ready(t, "cheapest")
    sr = await lt_stats_ready(t, want_chart=True)
    check(f"{L} laikotarpis išlieka po perkrovimo (ks.statsDays)", [b["t"] for b in sr.get("btns", []) if b["on"]] == ["Visi"], f"{sr.get('btns')}")
    await check_layout(t, f"{L} Pigiausia LT po laikotarpio keitimo")

    # 95 – irgi su grafiku; LPG – tik šiandiena -> paaiškinimas
    await t.js("document.querySelector('#cheap-fuel-seg .seg-btn[data-value=\"95\"]').click(); true")
    await asyncio.sleep(0.3)
    await tab_ready(t, "cheapest")
    s95 = await lt_stats_ready(t, want_chart=True)
    check_lt_stats(s95, f"{L} Pigiausia LT (95)", "95", chart=True)
    await t.js("document.querySelector('#cheap-fuel-seg .seg-btn[data-value=\"LPG\"]').click(); true")
    await asyncio.sleep(0.3)
    await tab_ready(t, "cheapest")
    slpg = await lt_stats_ready(t)
    check_lt_stats(slpg, f"{L} Pigiausia LT (LPG, 1 diena)", "LPG", chart=False)
    await check_layout(t, f"{L} Pigiausia LT (LPG)")
    errors(t, f"{L} statistika 95/LPG")
    await t.js("document.querySelector('#cheap-fuel-seg .seg-btn[data-value=\"D\"]').click(); true")
    await asyncio.sleep(0.3)
    await tab_ready(t, "cheapest")

    # ---- ⚙ -> „98 benzinas (opcija)“ -> „Rodomas“
    await t.js("document.getElementById('btn-settings').click(); true")
    await t.wait_for("!document.getElementById('sheet').hidden && [...document.querySelectorAll('#sheet-body .section-title')].some((h) => h.textContent.includes('98 benzinas (opcija)'))", 5)
    opt = await t.js("""(() => { const h = [...document.querySelectorAll('#sheet-body .section-title')].find((x) => x.textContent.includes('98 benzinas (opcija)'));
        if (!h) return null; let n = h.nextElementSibling; while (n && !n.classList.contains('seg')) n = n.nextElementSibling;
        return n ? { title: h.textContent, btns: [...n.querySelectorAll('.seg-btn')].map((b) => ({ t: b.textContent, on: b.getAttribute('aria-checked') === 'true',
                                                                                                   h: Math.round(b.getBoundingClientRect().height) })) } : { title: h.textContent }; })()""")
    check(f"{L} ⚙: „Kuro rūšys · 98 benzinas (opcija)“ – Paslėptas/Rodomas, numatyta Paslėptas",
          bool(opt) and [b["t"] for b in opt.get("btns", [])] == ["Paslėptas", "Rodomas"]
          and [b["on"] for b in opt["btns"]] == [True, False] and all(b["h"] >= 48 for b in opt["btns"]), f"{opt}")
    await check_layout(t, f"{L} nustatymai su 98 opcija", nav=False)
    await t.js("[...document.querySelectorAll('#sheet-body .seg-btn')].find((b) => b.textContent === 'Rodomas').click(); true")
    await asyncio.sleep(0.5)
    segs = await t.js(JS_FUEL_SEGS)
    check(f"{L} įjungus „Rodomas“ 98 atsiranda visose kuro juostose (95, 98, D, LPG, EV)",
          all(segs[k] == ["95", "98", "D", "LPG", "EV"] for k in ("fuel-seg", "map-fuel-seg", "cheap-fuel-seg", "fav-fuel-seg"))
          and segs["ls"] == "true", f"{segs}")
    await t.js("document.getElementById('sheet-close').click(); true")
    await t.wait_for("document.getElementById('sheet').hidden", 5)
    fuel_btns = await t.js("[...document.querySelectorAll('#cheap-fuel-seg .seg-btn')].map((b) => { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height), Math.round(r.right), b.scrollWidth > b.clientWidth + 1]; })")
    check(f"{L} 5 kuro mygtukai (su ⚡ EV) ≥48×48, telpa {vp.split('x')[0]} px, tekstas nenukirptas",
          len(fuel_btns) == 5 and all(w >= 48 and h >= 48 and r <= int(vp.split("x")[0]) and not c for w, h, r, c in fuel_btns), f"{fuel_btns}")
    await t.goto(f"{base}/?{VILNIUS}&tab=cheapest")
    await tab_ready(t, "cheapest")
    segs = await t.js(JS_FUEL_SEGS)
    check(f"{L} 98 išlieka po perkrovimo", segs["fuel-seg"] == ["95", "98", "D", "LPG", "EV"] and segs["ls"] == "true", f"{segs}")
    errors(t, f"{L} 98 įjungimas")

    # pasirinkus 98: TOP sąraše paaiškinimas, statistikos kortelė paslėpta, be klaidų
    await t.js("document.querySelector('#cheap-fuel-seg .seg-btn[data-value=\"98\"]').click(); true")
    await asyncio.sleep(0.8)
    # laukiame, kol #lt-stats pereis į paslėptą būseną (be race prieš skaitymą)
    await t.wait_for("(() => { const b = document.getElementById('lt-stats'); return !!b && b.hidden && !!document.querySelector('#cheapest-list .note-wrap'); })()", 10)
    s98 = await t.js("""({ hidden: document.getElementById('lt-stats').hidden, note: !!document.querySelector('#cheapest-list .note-wrap'),
                           checked: (document.querySelector('#cheap-fuel-seg [aria-checked=true]') || {}).dataset?.value })""")
    check(f"{L} 98: Pigiausia LT rodo 98 paaiškinimą, #lt-stats paslėpta", s98["hidden"] and s98["note"] and s98["checked"] == "98", f"{s98}")
    await check_layout(t, f"{L} Pigiausia LT (98)")
    # detalus langas su įjungta opcija – 4 eilutės (įskaitant 98)
    await t.js("document.querySelector('.bottom-nav .nav-btn[data-tab=nearby]').click(); true")
    await tab_ready(t, "nearby")
    await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"D\"]').click(); true")
    await asyncio.sleep(0.3)
    await tab_ready(t, "nearby")
    await t.js("document.querySelector('#nearby-list .card-main').click(); true")
    await t.wait_for("!document.getElementById('sheet').hidden && document.querySelectorAll('#sheet-body .pt-row').length > 0", 10)
    await asyncio.sleep(0.5)
    sheet = await t.js(JS_SHEET_FUELS)
    check(f"{L} įjungus 98 – detaliame lange 4 kuro rūšys (95, 98, D, LPG)", sheet_fuels_ok(sheet, show98=True), f"{sheet}")
    await check_layout(t, f"{L} detalus langas su 98", nav=False)
    await t.js("document.getElementById('sheet-close').click(); true")
    await t.wait_for("document.getElementById('sheet').hidden", 5)

    # ---- išjungus – 98 dingsta (pasirinktas 98 -> D)
    await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"98\"]').click(); true")
    await asyncio.sleep(0.5)
    await t.js("document.getElementById('btn-settings').click(); true")
    await t.wait_for("!document.getElementById('sheet').hidden && [...document.querySelectorAll('#sheet-body .seg-btn')].some((b) => b.textContent === 'Paslėptas')", 5)
    await t.js("[...document.querySelectorAll('#sheet-body .seg-btn')].find((b) => b.textContent === 'Paslėptas').click(); true")
    await asyncio.sleep(0.5)
    await t.js("document.getElementById('sheet-close').click(); true")
    await t.wait_for("document.getElementById('sheet').hidden", 5)
    segs = await t.js(JS_FUEL_SEGS)
    ls_fuel = await t.js("localStorage.getItem('ks.fuel')")
    check(f"{L} išjungus 98 dingsta iš visų juostų, pasirinkimas grįžta į D",
          all(segs[k] == ["95", "D", "LPG", "EV"] for k in ("fuel-seg", "map-fuel-seg", "cheap-fuel-seg", "fav-fuel-seg"))
          and segs["ls"] == "false" and segs["checked"] == "D" and ls_fuel == '"D"', f"{segs} ks.fuel={ls_fuel}")
    await t.reload()
    await tab_ready(t, "nearby")
    segs = await t.js(JS_FUEL_SEGS)
    check(f"{L} išjungtas 98 neatsiranda po perkrovimo", segs["fuel-seg"] == ["95", "D", "LPG", "EV"], f"{segs}")
    # ?fuel=98 URL be opcijos – 98 rodomas laikinai (pasirinktas), be klaidų
    await t.goto(f"{base}/?{VILNIUS}&tab=cheapest&fuel=98")
    await asyncio.sleep(1.0)
    segs = await t.js(JS_FUEL_SEGS)
    check(f"{L} ?fuel=98 be opcijos – 98 rodomas kaip pasirinktas (nedingsta pasirinkimas)",
          segs["fuel-seg"] == ["95", "98", "D", "LPG", "EV"] and segs["checked"] == "98", f"{segs}")
    await check_layout(t, f"{L} ?fuel=98")
    errors(t, f"{L} 98 išjungimas")


async def scenario_98_stats_viewport(browser_port: int, base: str, w: int, h: int):
    print(f"\n=== 98 opcija ir LT statistika (API), ekranas {w}×{h} ===")
    req = urllib.request.Request(f"http://127.0.0.1:{browser_port}/json/new?about:blank", method="PUT")
    target = json.load(urllib.request.urlopen(req))
    ws = await websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000)
    t = Tab(ws)
    try:
        for dom in ("Runtime", "Log", "Page", "Network"):
            await t.call(dom + ".enable")
        await t.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
        await t.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        await scenario_98_and_stats(t, base, f"{w}x{h}", "API")
    finally:
        await t.close()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{browser_port}/json/close/{target['id']}", timeout=5)
        except Exception:
            pass


# ----------------------------------------------------------------- scenarijai
async def scenario_viewport(browser_port: int, base: str, w: int, h: int):
    print(f"\n=== Ekranas {w}×{h} ===")
    req = urllib.request.Request(f"http://127.0.0.1:{browser_port}/json/new?about:blank", method="PUT")
    target = json.load(urllib.request.urlopen(req))
    ws = await websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000)
    t = Tab(ws)
    vp = f"{w}x{h}"
    try:
        for dom in ("Runtime", "Log", "Page", "Network"):
            await t.call(dom + ".enable")
        await t.call("Emulation.setDeviceMetricsOverride",
                     {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
        await t.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        await t.call("Network.clearBrowserCache")
        # Švarus localStorage šiam origin'ui
        await t.goto(base + "/")
        await t.js("localStorage.clear(); true")
        t.take_errors()

        # ---- 1. kiekvienas skirtukas (per URL ir per bottom nav paspaudimą)
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&theme=light")
        st = await tab_ready(t, "nearby")
        check(f"[{vp}] Artimiausios: rodomos kortelės", st["cards"] > 0, f"{st}")
        no_errors(t, f"[{vp}] Artimiausios")
        await check_layout(t, f"[{vp}] Artimiausios")

        for tab in ("map", "cheapest", "favorites", "nearby"):
            await t.js(f"document.querySelector('.bottom-nav .nav-btn[data-tab={tab}]').click(); true")
            st = await tab_ready(t, tab)
            cur = await t.js("(document.querySelector('.nav-btn[aria-current=page]')||{}).dataset.tab")
            check(f"[{vp}] {tab}: skirtukas atsidaro (aria-current)", st["visible"] and cur == tab, f"{st} current={cur}")
            if tab == "map":
                check(f"[{vp}] map: žymekliai su kainomis", st["markers"] > 0, f"{st}")
                has_price = await t.js("[...document.querySelectorAll('#map .leaflet-marker-icon')].some((e) => /\\d,\\d{2}/.test(e.textContent))")
                check(f"[{vp}] map: kaina rodoma žymeklyje", has_price)
            elif tab == "cheapest":
                check(f"[{vp}] cheapest: TOP sąrašas (1–10)", 0 < st["cards"] <= 10, f"{st}")
            elif tab == "favorites":
                check(f"[{vp}] favorites: tuščia būsena", st["cards"] == 0 and len(st["states"]) == 1, f"{st}")
            no_errors(t, f"[{vp}] {tab}")
            await check_layout(t, f"[{vp}] {tab}")

        # tamsus režimas – išdėstymas
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&theme=dark")
        await tab_ready(t, "nearby")
        theme = await t.js("document.documentElement.dataset.theme || document.documentElement.className")
        no_errors(t, f"[{vp}] tamsus režimas")
        await check_layout(t, f"[{vp}] tamsus režimas ({theme})")

        # ---- 2. kortelė -> detalus langas su Waze / Google Maps
        await t.js("document.querySelector('#nearby-list .card-main').click(); true")
        opened = await t.wait_for("!document.getElementById('sheet').hidden && document.querySelectorAll('#sheet-body .nav-actions a').length === 2", 10)
        check(f"[{vp}] detalus langas atsidaro paspaudus kortelę", opened)
        links = await t.js("[...document.querySelectorAll('#sheet-body .nav-actions a')].map((a) => ({t: a.textContent.trim(), href: a.href, rel: a.rel, target: a.target, w: Math.round(a.getBoundingClientRect().width), h: Math.round(a.getBoundingClientRect().height)}))") or []
        import re
        waze = next((x for x in links if x["t"] == "Waze"), None)
        gm = next((x for x in links if x["t"] == "Google Maps"), None)
        check(f"[{vp}] Waze nuoroda pagal specifikaciją", bool(waze and re.match(WAZE_RX, waze["href"])), f"{waze}")
        check(f"[{vp}] Google Maps nuoroda pagal specifikaciją", bool(gm and re.match(GMAPS_RX, gm["href"])), f"{gm}")
        check(f"[{vp}] navigacijos nuorodos noopener + ≥48 px aukščio",
              all("noopener" in x["rel"] and x["target"] == "_blank" and x["h"] >= 48 for x in links) and len(links) == 2, f"{links}")
        await t.wait_for("!document.querySelector('#sheet-body .chart-box .skeleton, #sheet-body .chart-box .spinner')", 10)
        await asyncio.sleep(1.0)
        sheet = await t.js(JS_SHEET_FUELS)
        check(f"[{vp}] detaliame lange 95/D/LPG (98 paslėptas, nes opcija išjungta ir 98 kainos nėra)",
              sheet_fuels_ok(sheet, show98=False), f"{sheet}")
        check(f"[{vp}] istorija: grafikas arba „Kaupiama istorija“", sheet["chart"] or "Kaupiama istorija" in sheet["note"], f"{sheet}")
        no_errors(t, f"[{vp}] detalus langas")
        await check_layout(t, f"[{vp}] detalus langas", nav=False)

        # ---- 3. ★ -> localStorage -> „Mano degalinės“
        sid = await t.js("Number(document.querySelector('#sheet .fav-btn').dataset.favId)")
        title = await t.js("document.getElementById('sheet-title').textContent")
        await t.js("document.querySelector('#sheet .fav-btn').click(); true")
        await asyncio.sleep(0.3)
        favs = await t.js("JSON.parse(localStorage.getItem('ks.favorites') || '[]')")
        # 5 etapas: [{id, key}] (senas formatas [id] taip pat suderinamas)
        fav_ids = [f.get("id") if isinstance(f, dict) else f for f in favs]
        check(f"[{vp}] ★ išsaugo localStorage (ks.favorites)", fav_ids == [sid], f"favorites={favs} id={sid}")
        pressed = await t.js("document.querySelector('#sheet .fav-btn').getAttribute('aria-pressed')")
        check(f"[{vp}] ★ mygtukas pažymėtas", pressed == "true", str(pressed))
        await t.js("document.getElementById('sheet-close').click(); true")
        await t.wait_for("document.getElementById('sheet').hidden", 5)
        card_star = await t.js(f"(document.querySelector('#nearby-list .fav-btn[data-fav-id=\"{sid}\"]') || {{}}).getAttribute?.('aria-pressed')")
        check(f"[{vp}] ★ sinchronizuojasi kortelėje sąraše", card_star == "true", str(card_star))
        await t.js("document.querySelector('.bottom-nav .nav-btn[data-tab=favorites]').click(); true")
        st = await tab_ready(t, "favorites")
        fav_titles = await t.js("[...document.querySelectorAll('#favorites-list .card-title')].map((e) => e.textContent)")
        check(f"[{vp}] „Mano degalinės“ rodo pažymėtą degalinę", st["cards"] == 1 and fav_titles == [title], f"{st} {fav_titles} vs {title!r}")
        no_errors(t, f"[{vp}] Mano degalinės (su ★)")
        await check_layout(t, f"[{vp}] Mano degalinės (su ★)")
        # išlieka po perkrovimo; be ?tab= – atkuriamas ir paskutinis skirtukas (ks.tab)
        await t.goto(f"{base}/?{VILNIUS}")
        st = await tab_ready(t, "favorites")
        check(f"[{vp}] ★ ir paskutinis skirtukas išlieka perkrovus", st["visible"] and st["cards"] == 1, f"{st}")
        no_errors(t, f"[{vp}] perkrovimas")

        # ---- 4. kuro pasirinkimas išlieka perkrovus
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby")
        await tab_ready(t, "nearby")
        await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"95\"]').click(); true")
        await asyncio.sleep(0.3)
        await tab_ready(t, "nearby")
        await t.js("document.querySelector('#radius-seg .seg-btn[data-value=\"10\"]').click(); true")
        await asyncio.sleep(0.3)
        await tab_ready(t, "nearby")
        await t.js("document.querySelector('#sort-seg .seg-btn[data-value=\"distance\"]').click(); true")
        await asyncio.sleep(0.3)
        await tab_ready(t, "nearby")
        await t.reload()
        await tab_ready(t, "nearby")
        sel = await t.js("""({ fuel: document.querySelector('#fuel-seg [aria-checked=true]')?.dataset.value,
                               mapFuel: document.querySelector('#map-fuel-seg [aria-checked=true]')?.dataset.value,
                               radius: document.querySelector('#radius-seg [aria-checked=true]')?.dataset.value,
                               sort: document.querySelector('#sort-seg [aria-checked=true]')?.dataset.value,
                               ls: localStorage.getItem('ks.fuel') })""")
        check(f"[{vp}] kuro rūšis išlieka perkrovus", sel["fuel"] == "95" and sel["mapFuel"] == "95" and sel["ls"] == '"95"', f"{sel}")
        check(f"[{vp}] spindulys ir rūšiavimas išlieka perkrovus", sel["radius"] == "10" and sel["sort"] == "distance", f"{sel}")
        no_errors(t, f"[{vp}] nustatymų išsaugojimas")

        # ---- 5. offline – rodomi išsaugoti duomenys
        # Grįžtame prie D (talpykla 95/10/distance jau yra), įkeliame D online, tada offline -> 95.
        await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"D\"]').click(); true")
        await asyncio.sleep(0.3)
        await tab_ready(t, "nearby")
        online_titles = await t.js("[...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent)")
        await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"95\"]').click(); true")
        await asyncio.sleep(0.3)
        await tab_ready(t, "nearby")
        cached95 = await t.js("[...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent)")
        t.take_errors()
        await t.call("Network.emulateNetworkConditions",
                     {"offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        await t.js("window.dispatchEvent(new Event('offline')); true")
        await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"D\"]').click(); true")
        await asyncio.sleep(0.5)
        await tab_ready(t, "nearby")
        await asyncio.sleep(0.5)
        off = await t.js("""({ titles: [...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent),
                               tag: (document.querySelector('#nearby-summary .cached-tag') || {}).textContent || '',
                               banner: document.getElementById('status-banner').hidden ? '' : document.getElementById('status-text').textContent,
                               errors: [...document.querySelectorAll('#nearby-list .state-box.error')].length })""")
        check(f"[{vp}] offline: rodomi išsaugoti duomenys (D)", off["titles"] == online_titles and off["errors"] == 0 and len(off["titles"]) > 0,
              f"{off} online={online_titles[:3]}")
        check(f"[{vp}] offline: pažymėta „išsaugota …“ ir rodomas pranešimas", "išsaugota" in off["tag"] and bool(off["banner"]), f"{off}")
        # Kitas skirtukas offline: „Mano degalinės“ iš talpyklos
        await t.js("document.querySelector('.bottom-nav .nav-btn[data-tab=favorites]').click(); true")
        st = await tab_ready(t, "favorites")
        check(f"[{vp}] offline: „Mano degalinės“ iš talpyklos", st["cards"] == 1, f"{st}")
        # Perkrovimas offline neįmanomas be Service Worker – tikriname tik, kad nėra JS klaidų
        no_errors(t, f"[{vp}] offline režimas", ignore_network=True)
        await check_layout(t, f"[{vp}] offline režimas")
        # Atkuriame tinklą – duomenys atsinaujina
        await t.call("Network.emulateNetworkConditions",
                     {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        await t.js("window.dispatchEvent(new Event('online')); true")
        await t.js("document.querySelector('.bottom-nav .nav-btn[data-tab=nearby]').click(); true")
        await t.js("document.querySelector('#fuel-seg .seg-btn[data-value=\"95\"]').click(); true")
        await asyncio.sleep(0.5)
        await tab_ready(t, "nearby")
        back = await t.js("[...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent)")
        check(f"[{vp}] grįžus ryšiui duomenys vėl kraunami", back == cached95 and len(back) > 0, f"{back[:3]}")
        t.take_errors(ignore_network=True)
    finally:
        await t.close()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{browser_port}/json/close/{target['id']}", timeout=5)
        except Exception:
            pass


# ------------------------------------------- 8 etapas (v0.8.1): supaprastinti Nustatymai
SETTINGS_FORBIDDEN_TEXT = ["apps.gedmira.lt", "http", "FastAPI", "Tailscale", "latest.json", "HTTPS"]


async def check_settings(t: Tab, label: str) -> None:
    """Nustatymų langas (v0.8.1): be adreso laukų ir techninių tekstų, Spalvų režimas – pirmas blokas,
    veikia spalvų režimas, 98 perjungiklis, duomenų eilutė su degalinių skaičiumi, „Išvalyti“.
    Sheet lieka atidarytas – kvietėjas uždaro."""
    await t.js("document.getElementById('btn-settings').click(); true")
    await t.wait_for("!document.getElementById('sheet').hidden && !!document.querySelector('#sheet-body .settings')", 8)
    # API režime eilutė užpildoma asinchroniškai iš /api/status
    await t.wait_for("(() => { const d = document.querySelector('#sheet-body .settings-data'); "
                     "return !!d && !/neįkelti/.test(d.textContent); })()", 8)
    info = await t.js("""(async () => {
        const body = document.getElementById('sheet-body');
        const txt = body.innerText;
        const firstH3 = body.querySelector('.settings > h3.section-title');
        const theme = body.querySelector('.settings > .seg[aria-label="Spalvų režimas"]');
        let ds = KS.api.dataStatus();
        if (!ds && KS.config.mode.kind === 'api') {
            const st = await (await fetch('/api/status')).json();
            ds = { loaded: true, stations: st.stations };
        }
        const dl = body.querySelector('.settings p.field-help.settings-data');
        const about = body.querySelector('.settings p.source-note.settings-about');
        return {
            inputs: body.querySelectorAll('#data-input, #api-input, input[type=url], input[type=text]').length,
            forbidden: ['apps.gedmira.lt', 'http', 'FastAPI', 'Tailscale', 'latest.json', 'HTTPS'].filter((x) => txt.includes(x)),
            firstTitle: firstH3 ? firstH3.textContent : '',
            themeFirst: !!theme && !!firstH3 && firstH3.nextElementSibling === theme,
            themeBtns: theme ? [...theme.querySelectorAll('.seg-btn')].map((b) => b.textContent) : [],
            seg98: !!body.querySelector('.settings .seg.seg-sm[aria-label="98 benzino rodymas"]'),
            dataLine: dl ? dl.textContent : null,
            dataN: ds && ds.loaded ? ds.stations : null,
            about: about ? about.textContent : null,
            clear: [...body.querySelectorAll('.settings button')].some((b) => b.textContent.trim() === 'Išvalyti išsaugotus duomenis'),
            ev: !!body.querySelector('.settings .source-note.ev-source-settings'),
        };
    })()""")
    check(f"{label} nustatymai: NĖRA #data-input / #api-input ir adresų laukų", info["inputs"] == 0, f"{info}")
    check(f"{label} nustatymų tekste nėra techninių terminų (apps.gedmira.lt, http, FastAPI, Tailscale, latest.json, HTTPS)",
          not info["forbidden"], f"{info['forbidden']}")
    check(f"{label} nustatymai: pirmas blokas – „Spalvų režimas“ (Auto / Šviesus / Tamsus)",
          info["firstTitle"] == "Spalvų režimas" and info["themeFirst"] and info["themeBtns"] == ["Auto", "Šviesus", "Tamsus"], f"{info}")
    check(f"{label} nustatymai: „98 benzino rodymas“ perjungiklis ir „Išvalyti išsaugotus duomenis“ yra",
          info["seg98"] and info["clear"], f"{info}")
    check(f"{label} nustatymai: EV šaltinio eilutė ir „Kuro Kainos 0.8.1“ apie programėlę",
          info["ev"] and bool(info["about"]) and "Kuro Kainos 0.8.1" in info["about"], f"{info}")
    n = info["dataN"]
    check(f"{label} nustatymai: duomenų eilutė rodo degalinių skaičių ir „duomenys atnaujinti“",
          n is not None and n > 0 and bool(info["dataLine"]) and re.match(rf"^{n} degalin\S* · duomenys atnaujinti ", info["dataLine"]) is not None,
          f"dataN={n} line={info['dataLine']!r}")

    # Spalvų režimas veikia: Tamsus -> data-theme=dark; Auto -> atributo nebėra
    click_seg = "[...document.querySelectorAll('#sheet-body .settings > .seg[aria-label=\"Spalvų režimas\"] .seg-btn')].find((b) => b.textContent === '{}').click(); true"
    await t.js(click_seg.format("Tamsus"))
    await asyncio.sleep(0.3)
    dark = await t.js("document.documentElement.getAttribute('data-theme')")
    checked = await t.js("(document.querySelector('#sheet-body .settings > .seg[aria-label=\"Spalvų režimas\"] [aria-checked=true]') || {}).textContent")
    check(f"{label} spalvų režimas: „Tamsus“ pritaikomas (data-theme=dark) ir pažymimas", dark == "dark" and checked == "Tamsus", f"data-theme={dark!r} checked={checked!r}")
    await t.js(click_seg.format("Auto"))
    await asyncio.sleep(0.3)
    auto = await t.js("document.documentElement.getAttribute('data-theme')")
    check(f"{label} spalvų režimas: „Auto“ grąžina automatinį (be data-theme)", auto is None, f"data-theme={auto!r}")

    # 98 perjungiklis: Rodomas -> Paslėptas (atgal į numatytąjį)
    click_98 = "[...document.querySelectorAll('#sheet-body .settings .seg.seg-sm[aria-label=\"98 benzino rodymas\"] .seg-btn')].find((b) => b.textContent === '{}').click(); true"
    await t.js(click_98.format("Rodomas"))
    await asyncio.sleep(0.3)
    on = await t.js("(document.querySelector('#sheet-body .settings .seg.seg-sm[aria-label=\"98 benzino rodymas\"] [aria-checked=true]') || {}).textContent")
    check(f"{label} 98 perjungiklis: „Rodomas“ pažymimas", on == "Rodomas", f"checked={on!r}")
    await t.js(click_98.format("Paslėptas"))
    await asyncio.sleep(0.3)
    off = await t.js("(document.querySelector('#sheet-body .settings .seg.seg-sm[aria-label=\"98 benzino rodymas\"] [aria-checked=true]') || {}).textContent")
    check(f"{label} 98 perjungiklis: grįžta į „Paslėptas“", off == "Paslėptas", f"checked={off!r}")

    # „Išvalyti išsaugotus duomenis“: pašalina ks.static.ev / ks.static.evstats talpyklą
    await t.js("KS.store.set('static.ev', {x: 1}); KS.store.set('static.evstats', {x: 1}); true")
    await t.js("[...document.querySelectorAll('#sheet-body .settings button')].find((b) => b.textContent.trim() === 'Išvalyti išsaugotus duomenis').click(); true")
    await asyncio.sleep(0.3)
    cleared = await t.js("localStorage.getItem('ks.static.ev') === null && localStorage.getItem('ks.static.evstats') === null")
    check(f"{label} „Išvalyti išsaugotus duomenis“ pašalina išsaugotą talpyklą", cleared is True, f"cleared={cleared}")


async def scenario_settings_viewport(browser_port: int, base: str, w: int, h: int):
    print(f"\n=== Nustatymai (API režimas), ekranas {w}×{h} ===")
    req = urllib.request.Request(f"http://127.0.0.1:{browser_port}/json/new?about:blank", method="PUT")
    target = json.load(urllib.request.urlopen(req))
    ws = await websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000)
    t = Tab(ws)
    try:
        for dom in ("Runtime", "Log", "Page", "Network"):
            await t.call(dom + ".enable")
        await t.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
        await t.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby")
        await tab_ready(t, "nearby")
        t.take_errors()
        label = f"[{w}x{h}][API]"
        await check_settings(t, label)
        await check_layout(t, f"{label} nustatymai", nav=False)
        await t.js("document.getElementById('sheet-close').click(); true")
        await t.wait_for("document.getElementById('sheet').hidden", 5)
        no_errors(t, f"{label} nustatymai")
    finally:
        await t.close()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{browser_port}/json/close/{target['id']}", timeout=5)
        except Exception:
            pass


async def run_all(base: str, chrome: str, browser_port: int, profile: str):
    proc = subprocess.Popen([chrome, "--headless=new", "--disable-gpu", "--no-first-run",
                             "--no-default-browser-check", "--hide-scrollbars", "--mute-audio",
                             "--disable-extensions", "--disable-background-networking",
                             f"--user-data-dir={profile}", f"--remote-debugging-port={browser_port}",
                             "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        wait_http(f"http://127.0.0.1:{browser_port}/json/version", 20)
        for w, h in VIEWPORTS:
            try:
                await scenario_viewport(browser_port, base, w, h)
            except Exception as exc:  # noqa: BLE001
                check(f"[{w}x{h}] scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
            try:
                await scenario_98_stats_viewport(browser_port, base, w, h)
            except Exception as exc:  # noqa: BLE001
                check(f"[{w}x{h}] 98/statistikos scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
            try:
                await scenario_settings_viewport(browser_port, base, w, h)
            except Exception as exc:  # noqa: BLE001
                check(f"[{w}x{h}] nustatymų scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--port", type=int, default=8767)
    ap.add_argument("--chrome-port", type=int, default=9347)
    args = ap.parse_args()

    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        print("SKIP: Chrome nerastas")
        return 0
    if not os.path.isfile(args.db):
        print(f"SKIP: DB nerasta: {args.db}")
        return 0

    work = tempfile.mkdtemp(prefix="ks-e2e-", dir=os.environ.get("TMPDIR"))
    log_path = os.path.join(work, "uvicorn.log")
    # Reali DB nekeičiama: dirbame su kopija, papildyta kelių dienų daily_stats.
    db_copy = os.path.join(work, "api_e2e.db")
    info = prepare_db_copy(args.db, db_copy)
    print(f"DB kopija {db_copy}: daily_stats={info['fuels']} šiandien={info['today']} ({info['today_fuels']})")
    env = dict(os.environ, KURO_DB_PATH=db_copy, DISABLE_SCHEDULER="1", PYTHONPATH=str(ROOT))
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app",
                                   "--host", "127.0.0.1", "--port", str(args.port), "--log-level", "warning"],
                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    base = f"http://127.0.0.1:{args.port}"
    try:
        wait_http(base + "/api/status", 30)
        status = json.load(urllib.request.urlopen(base + "/api/status", timeout=5))
        print(f"Serveris {base} (DB {db_copy}): stations={status.get('stations')} prices={status.get('prices')}")
        sd = json.load(urllib.request.urlopen(base + "/api/stats/daily?fuel=D&days=0", timeout=5))
        check("API /api/stats/daily?fuel=D&days=0 – ≥2 dienos testinėje DB", sd["count"] >= 2 and sd["enough_data"], f"count={sd['count']}")
        asyncio.run(run_all(base, chrome, args.chrome_port, os.path.join(work, "chrome-profile")))
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)

    return report(f"uvicorn log: {log_path}")


def report(where: str, title: str = "E2E") -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{title}: {len(RESULTS) - len(failed)} praėjo, {len(failed)} nepavyko, {len(XFAILS)} xfail ({where})")
    for name, _, detail in failed:
        print(f"  FAIL {name}: {detail}")
    for name, reason in XFAILS:
        print(f"  XFAIL {name}: {reason}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
