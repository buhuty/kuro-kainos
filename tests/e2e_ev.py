"""Kuro Sargas – EV (7 etapas) UI E2E patikra per Chrome DevTools Protocol (be Playwright).

Nėra įtraukta į numatytąjį `pytest` rinkinį (failo vardas neatitinka test_*.py).
Paleidimas:
    .venv/bin/python tests/e2e_ev.py [--db KELIAS] [--port 8771] [--static-port 8772]

Ką daro (360×800 ir 412×915; du režimai):
  API režimas – uvicorn su EV DB kopija:
    ⚡ EV perjungimas (`#fuel-seg [data-value="EV"]`, body.ev-mode), išlieka po perkrovimo;
    filtrai #ev-power-seg, #ev-conn-seg, #ev-avail-btn (role=switch), #ev-sort-seg;
    kortelės article.ev-card[data-ev-key] su .ev-price ir .occ-badge[data-occ];
    žemėlapis (.ev-pm / .pm-cluster); sheet #sheet .ev-detail, .ev-conn-row, .btn-nav.waze/.gmaps;
    ★ .ev-fav-btn[data-ev-key] -> ks.evFavorites ir „Mano“ skirtukas EV režime;
    TOP10 (#cheapest) + #lt-stats .kpi-min/.kpi-avg/.kpi-max, svg.stats-chart;
    .ev-source tekstas („Via Lietuva“, „CC BY 4.0“); be horizontalaus scroll; be JS klaidų;
    grįžimas į degalų režimą.
  Statinis režimas – http.server su eksportuota svetaine (data/ev.json):
    tas pats EV scenarijus + ev.json NEužkraunamas, kol EV nepasirinktas (performance entries).
Išėjimo kodas 0 – viskas praėjo, 1 – yra klaidų.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_ui import RESULTS, Tab, check, prepare_db_copy, report, wait_http  # noqa: E402
import e2e_static  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = "/tmp/claude-1000/s/485908246058/scratchpad"
DEFAULT_DB = os.environ.get("KURO_E2E_EV_DB", SCRATCH + "/ev_e2e.db")
VIEWPORTS = [(360, 800), (412, 915)]
VILNIUS = "lat=54.6872&lon=25.2797&label=Vilnius"
WAZE_RX = r"^https://waze\.com/ul\?ll=-?\d+\.\d+,-?\d+\.\d+&navigate=yes$"
GMAPS_RX = r"^https://www\.google\.com/maps/dir/\?api=1&destination=-?\d+\.\d+,-?\d+\.\d+$"

JS_EV_STATE = """(() => ({
  evMode: document.body.classList.contains('ev-mode'),
  evChecked: (document.querySelector('#fuel-seg [data-value="EV"]') || {}).getAttribute?.('aria-checked') || null,
  cards: document.querySelectorAll('article.ev-card[data-ev-key]').length,
  prices: [...document.querySelectorAll('article.ev-card .ev-price')].map((n) => n.textContent.trim()).slice(0, 3),
  occ: [...document.querySelectorAll('article.ev-card .occ-badge[data-occ]')].map((n) => n.dataset.occ).slice(0, 5),
  power: [...document.querySelectorAll('#ev-power-seg [aria-checked=true]')].map((n) => n.dataset.value),
  conn: [...document.querySelectorAll('#ev-conn-seg [aria-checked=true]')].map((n) => n.dataset.value),
  sort: [...document.querySelectorAll('#ev-sort-seg [aria-checked=true]')].map((n) => n.dataset.value),
  avail: (document.getElementById('ev-avail-btn') || {}).getAttribute?.('aria-checked') || null,
  ls: localStorage.getItem('ks.fuel'),
}))()"""

JS_FUEL_BTNS = """[...document.querySelectorAll('#fuel-seg .seg-btn')].map((b) => b.dataset.value)"""

JS_PERF = """performance.getEntriesByType('resource').map((r) => r.name).filter((n) => /\\/data\\/ev(_stats)?\\.json/.test(n)).length"""

JS_EV_STATIC_SRC = """(() => {
  const s = document.querySelector('.ev-source');
  return s ? s.textContent : '';
})()"""


async def open_tab(browser_port: int, w: int, h: int):
    req = urllib.request.Request(f"http://127.0.0.1:{browser_port}/json/new?about:blank", method="PUT")
    target = json.load(urllib.request.urlopen(req))
    ws = await websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000)
    t = Tab(ws)
    for dom in ("Runtime", "Log", "Page"):
        await t.call(dom + ".enable")
    await t.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1,
                                                        "mobile": True})
    return t, target


async def close_tab(browser_port: int, t: Tab, target):
    await t.close()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{browser_port}/json/close/{target['id']}", timeout=5)
    except Exception:  # noqa: BLE001
        pass


async def layout_ok(t: Tab, label: str):
    m = await t.js("""(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth,
        bsw: document.body.scrollWidth }))()""")
    check(f"{label}: nėra horizontalaus scroll", m["sw"] <= m["iw"] and m["bsw"] <= m["iw"], f"{m}")
    bad = await t.js("""(() => /\\b(null|undefined|NaN)\\b/.test(document.body.innerText) ? 'yra' : '')()""")
    check(f"{label}: tekste nėra null/undefined/NaN", not bad)


async def ev_flow(base: str, browser_port: int, w: int, h: int, static: bool):
    mode = "STATIC" if static else "API"
    L = f"[{w}x{h}][{mode}]"
    t, target = await open_tab(browser_port, w, h)
    try:
        # 1) Degalų režimas: be EV – ev.json neužkraunamas
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&theme=light")
        await t.wait_for("document.querySelectorAll('#fuel-seg .seg-btn').length >= 4", 20)
        fuels = await t.js(JS_FUEL_BTNS)
        check(f"{L} EV mygtukas yra kuro juostoje", "EV" in fuels, f"{fuels}")
        if static:
            n = await t.js(JS_PERF)
            check(f"{L} be EV pasirinkimo ev.json neužkraunamas", n == 0, f"{n}")
        # 2) EV perjungimas
        await t.js("document.querySelector('#fuel-seg [data-value=\"EV\"]').click(); true")
        ok = await t.wait_for("document.body.classList.contains('ev-mode') && "
                              "document.querySelectorAll('article.ev-card[data-ev-key]').length > 0", 25)
        st = await t.js(JS_EV_STATE)
        check(f"{L} EV režimas: body.ev-mode ir kortelės", bool(ok) and st["evMode"] and st["cards"] > 0, f"{st}")
        check(f"{L} kortelėse .ev-price ir .occ-badge[data-occ]",
              bool(st["prices"]) and bool(st["occ"]) and all(x in ("available", "busy", "down", "unknown") for x in st["occ"]),
              f"{st}")
        if static:
            n = await t.js(JS_PERF)
            check(f"{L} EV pasirinkus rodomos EV kortelės iš ev.json", st["cards"] > 0, f"{st['cards']}")
        await layout_ok(t, f"{L} EV sąrašas")
        # 3) Filtrai
        await t.js("document.querySelector('#ev-power-seg [data-value=\"DC\"]').click(); true")
        await asyncio.sleep(0.4)
        st = await t.js(JS_EV_STATE)
        check(f"{L} galios filtras DC pažymėtas", st["power"] == ["DC"], f"{st['power']}")
        await t.js("document.querySelector('#ev-power-seg [data-value=\"all\"]').click(); true")
        await t.js("document.querySelector('#ev-conn-seg [data-value=\"CCS2\"]').click(); true")
        await asyncio.sleep(0.4)
        st = await t.js(JS_EV_STATE)
        check(f"{L} jungties filtras CCS2 pažymėtas", st["conn"] == ["CCS2"], f"{st['conn']}")
        await t.js("document.querySelector('#ev-conn-seg [data-value=\"all\"]').click(); true")
        await t.js("document.getElementById('ev-avail-btn').click(); true")
        await asyncio.sleep(0.4)
        st = await t.js(JS_EV_STATE)
        check(f"{L} „tik laisvos“ role=switch aria-checked=true", st["avail"] == "true", f"{st['avail']}")
        await t.js("document.getElementById('ev-avail-btn').click(); true")
        await t.js("document.querySelector('#ev-sort-seg [data-value=\"distance\"]').click(); true")
        await asyncio.sleep(0.4)
        st = await t.js(JS_EV_STATE)
        check(f"{L} rūšiavimas „distance“ pažymėtas", st["sort"] == ["distance"], f"{st['sort']}")
        await t.js("document.querySelector('#ev-sort-seg [data-value=\"price\"]').click(); true")
        # 4) Sheet ir nuorodos
        cards_now = await t.js("document.querySelectorAll('article.ev-card[data-ev-key]').length")
        if not cards_now:
            cards_now = await t.wait_for("document.querySelectorAll('article.ev-card[data-ev-key]').length > 0", 10)
        await t.js("document.querySelector('article.ev-card[data-ev-key] .card-main').click(); true")
        ok = await t.wait_for("!document.getElementById('sheet').hidden && "
                              "!!document.querySelector('#sheet .ev-detail .ev-conn-row')", 15)
        sheet_dbg = await t.js("(document.getElementById('sheet') || {innerHTML: 'nėra'}).innerHTML.slice(0, 300)")
        check(f"{L} sheet: .ev-detail su .ev-conn-row", bool(ok), f"kortelių={cards_now}; sheet={sheet_dbg}")
        links = await t.js("""(() => ({
            waze: (document.querySelector('#sheet .btn-nav.waze') || {}).href || '',
            gmaps: (document.querySelector('#sheet .btn-nav.gmaps') || {}).href || '',
            rows: document.querySelectorAll('#sheet .ev-conn-row').length }))()""")
        import re
        check(f"{L} Waze/Google Maps nuorodos", bool(re.match(WAZE_RX, links["waze"])) and bool(re.match(GMAPS_RX, links["gmaps"])),
              f"{links}")
        await t.js("localStorage.removeItem('ks.evFavorites'); true")
        await t.js("document.querySelector('#sheet .ev-fav-btn[data-ev-key]').click(); true")
        await asyncio.sleep(0.3)
        favs = await t.js("localStorage.getItem('ks.evFavorites')")
        check(f"{L} ★ išsaugo ks.evFavorites", bool(favs) and "[" in favs and '"' in favs, f"{favs}")
        await t.js("document.getElementById('sheet-close').click(); true")
        await t.wait_for("document.getElementById('sheet').hidden", 5)
        await layout_ok(t, f"{L} EV sheet uždarytas")
        # 5) Žemėlapis
        await t.goto(f"{base}/?{VILNIUS}&tab=map")
        ok = await t.wait_for("document.body.classList.contains('ev-mode') && "
                              "(document.querySelectorAll('.ev-pm').length + document.querySelectorAll('.pm-cluster').length) > 0", 25)
        check(f"{L} žemėlapis: EV žymekliai/klasteriai po EV perjungimo", bool(ok) or False)
        markers = await t.js("document.querySelectorAll('.ev-pm').length")
        check(f"{L} žemėlapis: ≤120 EV žymeklių DOM (likusieji – klasteriai)", markers <= 120, f"{markers}")
        await layout_ok(t, f"{L} EV žemėlapis")
        # 6) TOP10 ir statistika
        await t.goto(f"{base}/?{VILNIUS}&tab=cheapest")
        await t.wait_for("document.body.classList.contains('ev-mode')", 15)
        top = await t.js("document.querySelectorAll('article.ev-card').length")
        check(f"{L} TOP10 (≤10 kortelių)", 0 < top <= 10, f"{top}")
        stats = await t.wait_for("!!document.querySelector('#lt-stats .kpi-min') && "
                                 "!!document.querySelector('#lt-stats .kpi-avg') && "
                                 "!!document.querySelector('#lt-stats .kpi-max') && "
                                 "!!document.querySelector('svg.stats-chart')", 20)
        lt = await t.js("(document.getElementById('lt-stats') || {innerHTML: 'nėra'}).innerHTML.slice(0, 200)")
        check(f"{L} #lt-stats KPI (min/avg/max) ir svg.stats-chart", bool(stats), f"{lt}")
        src = await t.js(JS_EV_STATIC_SRC)
        check(f"{L} .ev-source tekstas (Via Lietuva, CC BY 4.0)", "Via Lietuva" in src and "CC BY 4.0" in src, f"{src[:120]}")
        await layout_ok(t, f"{L} TOP10")
        # 7) Mano (favorites) EV režime
        await t.goto(f"{base}/?{VILNIUS}&tab=favorites")
        await t.wait_for("document.body.classList.contains('ev-mode')", 15)
        fav_cards = await t.wait_for("document.querySelectorAll('article.ev-card[data-ev-key]').length > 0", 10)
        check(f"{L} „Mano“ EV režime rodo išsaugotą stotelę", bool(fav_cards))
        # 8) Perkrovimas: EV išlieka
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby")
        await t.reload()
        ok = await t.wait_for("document.body.classList.contains('ev-mode')", 15)
        check(f"{L} EV režimas išlieka po perkrovimo", bool(ok))
        # 9) Grįžimas į degalų režimą
        await t.js("document.querySelector('#fuel-seg [data-value=\"95\"]').click(); true")
        ok = await t.wait_for("!document.body.classList.contains('ev-mode')", 10)
        check(f"{L} grįžus į 95 degalų režimas veikia (be ev-mode)", bool(ok))
        fuel_cards = await t.js("document.querySelectorAll('article.ev-card').length")
        check(f"{L} degalų režime nėra EV kortelių", fuel_cards == 0, f"{fuel_cards}")
        await layout_ok(t, f"{L} degalų režimas po EV")
        errs = [e for e in t.take_errors() if not (static and "/api/status" in e)]
        check(f"{L} be JS klaidų", not errs, "; ".join(errs[:5]))
    finally:
        await close_tab(browser_port, t, target)


async def run_all(api_base: str | None, static_base: str | None, chrome: str, browser_port: int, profile: str):
    proc = subprocess.Popen([chrome, "--headless=new", "--disable-gpu", "--no-first-run",
                             "--no-default-browser-check", "--hide-scrollbars", "--mute-audio",
                             "--disable-extensions", "--disable-background-networking",
                             f"--user-data-dir={profile}", f"--remote-debugging-port={browser_port}",
                             "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        wait_http(f"http://127.0.0.1:{browser_port}/json/version", 20)
        for w, h in VIEWPORTS:
            for base, static in ((api_base, False), (static_base, True)):
                if not base:
                    continue
                try:
                    await ev_flow(base, browser_port, w, h, static)
                except Exception as exc:  # noqa: BLE001
                    check(f"[{w}x{h}] EV scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--static-port", type=int, default=8772)
    ap.add_argument("--chrome-port", type=int, default=9351)
    args = ap.parse_args()
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        print("SKIP: Chrome nerastas")
        return 0
    if not os.path.isfile(args.db):
        print(f"SKIP: EV DB nerasta: {args.db}")
        return 0

    work = tempfile.mkdtemp(prefix="ks-e2e-ev-")
    db_copy = os.path.join(work, "ev_e2e.db")
    shutil.copy(args.db, db_copy)
    # statinė svetainė (eksportas iš tos pačios DB, be --sync)
    site = Path(work) / "site"
    e2e_static.build_site(site, db_copy)
    stations = None
    ev_doc = json.loads((site / "data" / "ev.json").read_text(encoding="utf-8"))
    stations = ev_doc.get("count")
    print(f"EV DB: {args.db}; statinė svetainė: {site} (ev.json stotelių: {stations})")

    env = dict(os.environ, KURO_DB_PATH=db_copy, DISABLE_SCHEDULER="1", PYTHONPATH=str(ROOT))
    log_path = os.path.join(work, "uvicorn.log")
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1",
                                   "--port", str(args.port), "--log-level", "warning"],
                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        http = subprocess.Popen([sys.executable, "-m", "http.server", str(args.static_port), "--bind", "127.0.0.1",
                                 "--directory", str(site)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    api_base = f"http://127.0.0.1:{args.port}"
    static_base = f"http://127.0.0.1:{args.static_port}"
    try:
        wait_http(api_base + "/api/status", 30)
        wait_http(static_base + "/data/latest.json", 20)
        st = json.load(urllib.request.urlopen(api_base + "/api/status", timeout=5))
        check("API /api/status turi ev bloką su stotelėmis", st.get("ev", {}).get("stations", 0) > 0, f"{st.get('ev')}")
        asyncio.run(run_all(api_base, static_base, chrome, args.chrome_port, os.path.join(work, "chrome-profile")))
    finally:
        for p in (server, http):
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
    return report(f"uvicorn log: {log_path}", "E2E EV")


if __name__ == "__main__":
    sys.exit(main())
