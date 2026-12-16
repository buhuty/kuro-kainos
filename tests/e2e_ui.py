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


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(("  PASS " if ok else "  FAIL ") + name + (f" – {detail}" if detail and not ok else ""))
    return ok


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
        sheet = await t.js("""(() => { const b = document.getElementById('sheet-body');
            return { fuels: b.querySelectorAll('.pt-row').length, chart: !!b.querySelector('.chart-box svg, .chart-box canvas'),
                     note: (b.querySelector('.chart-box') || {}).textContent || '', star: !!document.querySelector('#sheet .fav-btn') }; })()""")
        check(f"[{vp}] detaliame lange 4 kuro rūšys", sheet["fuels"] == 4, f"{sheet}")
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
    env = dict(os.environ, KURO_DB_PATH=args.db, DISABLE_SCHEDULER="1", PYTHONPATH=str(ROOT))
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app",
                                   "--host", "127.0.0.1", "--port", str(args.port), "--log-level", "warning"],
                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    base = f"http://127.0.0.1:{args.port}"
    try:
        wait_http(base + "/api/status", 30)
        status = json.load(urllib.request.urlopen(base + "/api/status", timeout=5))
        print(f"Serveris {base} (DB {args.db}): stations={status.get('stations')} prices={status.get('prices')}")
        asyncio.run(run_all(base, chrome, args.chrome_port, os.path.join(work, "chrome-profile")))
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\nE2E: {len(RESULTS) - len(failed)} praėjo, {len(failed)} nepavyko (uvicorn log: {log_path})")
    for name, _, detail in failed:
        print(f"  FAIL {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
