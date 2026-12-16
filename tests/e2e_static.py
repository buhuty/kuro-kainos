"""Kuro Sargas – UI E2E patikra STATINIAME HTTPS režime (be FastAPI), per Chrome DevTools Protocol.

Nėra įtraukta į numatytąjį `pytest` rinkinį (failo vardas neatitinka test_*.py).
Paleidimas:
    .venv/bin/python tests/e2e_static.py [--db KELIAS] [--site KATALOGAS] [--port 8768]

Ką daro:
  1. Sukuria svetainę SITE = frontend/ kopija + data/ (python -m backend.export_static --db DB, be --sync);
  2. Paleidžia `python3 -m http.server PORT` iš SITE (jokio FastAPI – /api/status grąžina 404);
  3. Paleidžia VIENĄ headless Chrome ir 360×800 bei 412×915 ekranams tikrina:
     - automatiškai parinktas statinis režimas (source=local, dataBase=…/data/);
     - visi 4 skirtukai be JS klaidų (ignoruojamas tik numatytas /api/status 404);
     - šviežumo ženkleliai, žemėlapio žymekliai su kainomis, TOP 10;
     - history.json parsiunčiamas TIK atidarius detalų langą (lazy) ir tik vieną kartą;
     - detalaus lango istorijos grafikas (SVG);
     - miestų pasiūlymai („siau“ → Šiauliai), be tinklo užklausų rašant;
     - Photon paieška (MOCK per Fetch.requestPaused – jokių realių užklausų): validacija, XSS;
     - ★ išsaugo {id, key} (key = OSM raktas iš latest.json);
     - nustatymų indikatorius „Automatinis (HTTPS duomenys)“;
     - offline: latest.json talpykla localStorage, „šalto“ variklio atkūrimas iš jos;
     - nėra horizontalaus scroll, nėra null/undefined/NaN tekste;
     - sugadintas latest.json (schema_version 2, „NaN“ reikšmės, ne-JSON, sugadintas atnaujinimas
       turint talpyklą) – programa nelūžta, rodo klaidą arba praleidžia blogą įrašą.
  4. Uždaro tik savo Chrome ir http.server procesus.
Išėjimo kodas 0 – viskas praėjo, 1 – yra klaidų.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e_ui as base_e2e  # noqa: E402  – pernaudojamos CDP pagalbinės funkcijos
from e2e_ui import (  # noqa: E402
    JS_SHEET_FUELS, JS_TAB_STATE, RESULTS, STATS_PAST_DAYS, Tab, check, check_layout, check_settings, prepare_db_copy,
    report, scenario_98_and_stats, sheet_fuels_ok, tab_ready, wait_http,
)

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = "/tmp/claude-1000/s/981833013235/scratchpad"
DEFAULT_DB = os.environ.get("KURO_E2E_DB", SCRATCH + "/api.db")
DEFAULT_SITE = os.environ.get("KURO_E2E_SITE", SCRATCH + "/site_e2e")
VIEWPORTS = [(360, 800), (412, 915)]
INFO: dict = {}  # pvz. INFO["n_valid"] – kiek degalinių praeina validaciją su geru latest.json
VILNIUS = "lat=54.6872&lon=25.2797&label=Vilnius"

PHOTON_MOCK = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [25.2797, 54.6872]},
         "properties": {"countrycode": "LT", "name": "Gedimino prospektas", "street": "Gedimino pr.",
                        "housenumber": "1", "city": "Vilnius"}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [23.9036, 54.8985]},
         "properties": {"countrycode": "LT", "street": "Laisvės al.", "housenumber": "<img src=x onerror=window.__xss=1>",
                        "city": "Kaunas"}},
        # už Lietuvos ribų – turi būti atmesta
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [13.4, 52.5]},
         "properties": {"countrycode": "DE", "name": "Berlin"}},
        # ne skaitinės koordinatės – turi būti atmesta
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": ["25.1", "54.6"]},
         "properties": {"countrycode": "LT", "name": "Blogos koordinatės"}},
    ],
}


class StaticTab(Tab):
    """Tab + tinklo užklausų žurnalas ir Fetch.requestPaused mock'ai (Photon, latest.json)."""

    def __init__(self, ws):
        self.requests: list[str] = []
        self.photon_calls: list[str] = []
        self.latest_override: bytes | None = None
        self.latest_fulfilled = 0
        self.stats_override: tuple[int, bytes] | None = None
        self.ignored: list[str] = []
        super().__init__(ws)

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
                elif m == "Network.requestWillBeSent":
                    self.requests.append(p.get("request", {}).get("url", ""))
                elif m == "Fetch.requestPaused":
                    asyncio.get_running_loop().create_task(self._on_paused(p))
        except websockets.ConnectionClosed:
            pass

    async def _on_paused(self, p):
        rid = p["requestId"]
        url = p.get("request", {}).get("url", "")
        try:
            if "photon.komoot.io" in url:
                self.photon_calls.append(url)
                await self._fulfill(rid, json.dumps(PHOTON_MOCK).encode(), "application/json")
            elif "/data/stats.json" in url and self.stats_override is not None:
                await self._fulfill(rid, self.stats_override[1], "application/json", self.stats_override[0])
            elif "/data/latest.json" in url and self.latest_override is not None:
                self.latest_fulfilled += 1
                await self._fulfill(rid, self.latest_override, "application/json")
            else:
                await self.call("Fetch.continueRequest", {"requestId": rid})
        except Exception:  # noqa: BLE001 – užklausa galėjo būti atšaukta
            pass

    async def _fulfill(self, rid, body: bytes, ctype: str, code: int = 200):
        await self.call("Fetch.fulfillRequest", {
            "requestId": rid, "responseCode": code,
            "responseHeaders": [{"name": "Content-Type", "value": ctype},
                                {"name": "Access-Control-Allow-Origin", "value": "*"},
                                {"name": "Cache-Control", "value": "no-store"}],
            "body": base64.b64encode(body).decode()})

    def take_errors(self, ignore_network: bool = False) -> list[str]:
        out = super().take_errors(ignore_network)
        # Numatyta: režimo zondas /api/status statiniame serveryje grąžina 404.
        probe = [e for e in out if "/api/status" in e and "404" in e]
        self.ignored.extend(probe)
        return [e for e in out if e not in probe]

    def hist_requests(self) -> int:
        return sum(1 for u in self.requests if re.search(r"/data/history\.json(\?|$)", u))


def no_errors(t: Tab, label: str, ignore_network: bool = False, only_exc: bool = False):
    errs = t.take_errors(ignore_network)
    if only_exc:
        info = [e for e in errs if not e.startswith("EXC")]
        if info:
            print(f"    (info) {label}: ne-EXC pranešimai: {'; '.join(info[:3])}")
        errs = [e for e in errs if e.startswith("EXC")]
    check(f"{label}: be JS klaidų", not errs, "; ".join(errs[:5]))


async def click(t: Tab, sel: str):
    await t.js(f"document.querySelector({json.dumps(sel)}).click(); true")


async def type_into(t: Tab, sel: str, text: str):
    await t.js(f"""(() => {{ const i = document.querySelector({json.dumps(sel)}); i.focus(); i.value = {json.dumps(text)};
        i.dispatchEvent(new Event('input', {{bubbles: true}})); return true; }})()""")


async def open_tab(browser_port: int):
    req = urllib.request.Request(f"http://127.0.0.1:{browser_port}/json/new?about:blank", method="PUT")
    target = json.load(urllib.request.urlopen(req))
    ws = await websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000)
    t = StaticTab(ws)
    for dom in ("Runtime", "Log", "Page", "Network"):
        await t.call(dom + ".enable")
    await t.call("Fetch.enable", {"patterns": [{"urlPattern": "*photon.komoot.io*", "requestStage": "Request"},
                                               {"urlPattern": "*/data/latest.json*", "requestStage": "Request"},
                                               {"urlPattern": "*/data/stats.json*", "requestStage": "Request"}]})
    return t, target


async def close_tab(browser_port: int, t: Tab, target):
    await t.close()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{browser_port}/json/close/{target['id']}", timeout=5)
    except Exception:  # noqa: BLE001
        pass


# ----------------------------------------------------------------- scenarijai
async def scenario_viewport(browser_port: int, base: str, w: int, h: int, latest: dict):
    print(f"\n=== Statinis režimas, ekranas {w}×{h} ===")
    t, target = await open_tab(browser_port)
    vp = f"{w}x{h}"
    try:
        await t.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
        await t.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        await t.call("Network.clearBrowserCache")
        await t.goto(base + "/")
        await t.js("localStorage.clear(); true")
        t.take_errors()
        t.requests.clear()

        # ---- 1. automatinis režimas
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&theme=light")
        st = await tab_ready(t, "nearby")
        mode = await t.js("({kind: KS.config.mode.kind, source: KS.config.mode.source, dataBase: KS.config.mode.dataBase, apiBase: KS.config.apiBase})")
        check(f"[{vp}] automatiškai parinktas statinis režimas (./data/)",
              mode["kind"] == "static" and mode["source"] == "local" and mode["dataBase"] == base + "/data/", f"{mode}")
        check(f"[{vp}] Artimiausios: rodomos kortelės", st["cards"] > 0, f"{st}")
        badges = await t.js("""[...document.querySelectorAll('#nearby-list .fresh-badge')].map((b) => ({
            cls: [...b.classList].filter((c) => ['fresh','aging','stale','none'].includes(c))[0] || '', text: b.textContent }))""")
        check(f"[{vp}] šviežumo ženkleliai (fresh/aging/stale + „atnaujinta prieš …“)",
              len(badges) > 0 and all(b["cls"] in ("fresh", "aging", "stale") for b in badges)
              and all(re.search(r"Atnaujinta (prieš \d+ (min|val|d)\.|ką tik)", b["text"]) for b in badges),
              f"{badges[:4]}")
        banner = await t.js("document.getElementById('status-banner').hidden ? '' : document.getElementById('status-text').textContent")
        check(f"[{vp}] statinio režimo juosta „Duomenys atnaujinti …“", banner.startswith("Duomenys atnaujinti"), repr(banner))
        no_errors(t, f"[{vp}] Artimiausios")
        check(f"[{vp}] klaidų gaudyklė veikia (numatytas /api/status 404 užfiksuotas ir ignoruotas)",
              len(t.ignored) >= 1, f"{t.ignored}")
        await check_layout(t, f"[{vp}] Artimiausios")
        api_calls = [u for u in t.requests if "/api/" in u and "/api/status" not in u]
        check(f"[{vp}] jokių /api/* užklausų išskyrus zondą /api/status", not api_calls, f"{api_calls[:3]}")

        # ---- 2. visi skirtukai
        for tab in ("map", "cheapest", "favorites", "nearby"):
            await click(t, f".bottom-nav .nav-btn[data-tab={tab}]")
            st = await tab_ready(t, tab)
            cur = await t.js("(document.querySelector('.nav-btn[aria-current=page]')||{}).dataset.tab")
            check(f"[{vp}] {tab}: skirtukas atsidaro", st["visible"] and cur == tab, f"{st} current={cur}")
            if tab == "map":
                check(f"[{vp}] map: žymekliai", st["markers"] > 0, f"{st}")
                has_price = await t.js("[...document.querySelectorAll('#map .leaflet-marker-icon')].some((e) => /\\d,\\d{2}/.test(e.textContent))")
                check(f"[{vp}] map: kaina žymeklyje", has_price)
            elif tab == "cheapest":
                check(f"[{vp}] cheapest: TOP sąrašas (1–10)", 0 < st["cards"] <= 10, f"{st}")
                cities = await t.js("document.querySelectorAll('#city-select option').length")
                check(f"[{vp}] cheapest: miestų filtras užpildytas", cities > 2, f"options={cities}")
            elif tab == "favorites":
                check(f"[{vp}] favorites: tuščia būsena", st["cards"] == 0 and len(st["states"]) == 1, f"{st}")
            no_errors(t, f"[{vp}] {tab}")
            await check_layout(t, f"[{vp}] {tab}")
        check(f"[{vp}] history.json NEparsiųstas, kol neatidarytas detalus langas", t.hist_requests() == 0,
              f"{[u for u in t.requests if 'history' in u]}")

        # ---- 3. detalus langas + lazy history.json + grafikas
        # Renkamės degalinę, kurios istorijoje (D) yra ≥2 taškai – kad grafikas tikrai būtų nubraižytas.
        await click(t, "#nearby-list .card-main")
        opened = await t.wait_for("!document.getElementById('sheet').hidden && document.querySelectorAll('#sheet-body .nav-actions a').length === 2", 10)
        check(f"[{vp}] detalus langas atsidaro", opened)
        await t.wait_for("!document.querySelector('#sheet-body .chart-box .sk')", 10)
        await asyncio.sleep(0.5)
        n_hist = t.hist_requests()
        check(f"[{vp}] history.json parsiųstas atidarius detalų langą (lazy, 1 kartą)", n_hist == 1, f"užklausų={n_hist}")
        sheet = await t.js(JS_SHEET_FUELS)
        check(f"[{vp}] detaliame lange 95/D/LPG (98 paslėptas, nes opcija išjungta ir 98 kainos nėra)",
              sheet_fuels_ok(sheet, show98=False), f"{sheet}")
        check(f"[{vp}] istorija: grafikas arba „Kaupiama istorija“ (ne klaida)",
              sheet["chart"] or "Kaupiama istorija" in sheet["note"], f"{sheet}")
        no_errors(t, f"[{vp}] detalus langas")
        await check_layout(t, f"[{vp}] detalus langas", nav=False)

        # ★ -> {id, key}
        sid = await t.js("Number(document.querySelector('#sheet .fav-btn').dataset.favId)")
        title = await t.js("document.getElementById('sheet-title').textContent")
        await click(t, "#sheet .fav-btn")
        await asyncio.sleep(0.3)
        favs = await t.js("JSON.parse(localStorage.getItem('ks.favorites') || '[]')")
        exp_key = next((s.get("key") for s in latest["stations"] if s["id"] == sid), None)
        check(f"[{vp}] ★ išsaugo [{{id, key}}] (key iš latest.json)",
              favs == [{"id": sid, "key": exp_key}] and bool(exp_key), f"favorites={favs} laukta key={exp_key}")
        await click(t, "#sheet-close")
        await t.wait_for("document.getElementById('sheet').hidden", 5)

        # Degalinė su ≥2 istorijos taškais -> grafikas privalomas
        rich = await t.js("""(() => { const h = KS.staticEngine._state.hist; if (!h) return null;
            const db = KS.staticEngine.db;
            for (const [sid, per] of Object.entries(h.stations)) {
              for (const f of ['D', '95', 'LPG']) { if (per[f] && per[f].length >= 2 && db.byId.get(Number(sid)) && db.byId.get(Number(sid)).prices[f]) {
                const s = db.byId.get(Number(sid)); return { id: s.id, fuel: f, lat: s.lat, lon: s.lon }; } } }
            return null; })()""")
        if rich:
            await t.goto(f"{base}/?lat={rich['lat']}&lon={rich['lon']}&label=Testas&tab=nearby&fuel={rich['fuel']}")
            await tab_ready(t, "nearby")
            await click(t, "#nearby-list .card-main")
            await t.wait_for("!document.getElementById('sheet').hidden", 10)
            await t.wait_for("!document.querySelector('#sheet-body .chart-box .sk')", 10)
            await asyncio.sleep(0.5)
            ch = await t.js("""({ svg: !!document.querySelector('#sheet-body .chart-box svg'),
                                  foot: (document.querySelector('#sheet-body .chart-foot') || {}).textContent || '',
                                  note: (document.querySelector('#sheet-body .chart-box') || {}).textContent || '' })""")
            check(f"[{vp}] istorijos grafikas (SVG) degalinei su ≥2 kainų pokyčiais",
                  ch["svg"] and "Min." in ch["foot"], f"{rich} {ch}")
            check(f"[{vp}] perkrovus puslapį history.json vėl lazy (1 užklausa po atidarymo)", t.hist_requests() == 2,
                  f"viso history užklausų={t.hist_requests()}")
            # antras atidarymas – iš atminties (be naujos užklausos)
            await click(t, "#sheet-close")
            await t.wait_for("document.getElementById('sheet').hidden", 5)
            await click(t, "#nearby-list .card-main")
            await t.wait_for("!document.getElementById('sheet').hidden && !document.querySelector('#sheet-body .chart-box .sk')", 10)
            await asyncio.sleep(0.3)
            check(f"[{vp}] pakartotinis detalus langas – history.json iš atminties", t.hist_requests() == 2, f"{t.hist_requests()}")
            no_errors(t, f"[{vp}] istorijos grafikas")
            await check_layout(t, f"[{vp}] istorijos grafikas", nav=False)
            await click(t, "#sheet-close")
            await t.wait_for("document.getElementById('sheet').hidden", 5)
        else:
            check(f"[{vp}] history.json turi degalinę su ≥2 taškais (grafikui)", False, "nerasta")

        # „Mano degalinės“
        await t.goto(f"{base}/?{VILNIUS}&tab=favorites")
        st = await tab_ready(t, "favorites")
        fav_titles = await t.js("[...document.querySelectorAll('#favorites-list .card-title')].map((e) => e.textContent)")
        check(f"[{vp}] „Mano degalinės“ rodo pažymėtą degalinę", st["cards"] == 1 and fav_titles == [title], f"{st} {fav_titles} vs {title!r}")
        no_errors(t, f"[{vp}] Mano degalinės")
        await check_layout(t, f"[{vp}] Mano degalinės")

        # ---- 4. miestų pasiūlymai (lokalūs, be tinklo)
        await click(t, ".bottom-nav .nav-btn[data-tab=nearby]")
        await tab_ready(t, "nearby")
        before = len(t.requests)
        await type_into(t, "#search-input", "siau")
        await asyncio.sleep(0.4)
        sug = await t.js("""({ hidden: document.getElementById('search-suggest').hidden,
                               labels: [...document.querySelectorAll('#search-suggest .suggest-label')].map((e) => e.textContent),
                               subs: [...document.querySelectorAll('#search-suggest .suggest-sub')].map((e) => e.textContent) })""")
        new_reqs = [u for u in t.requests[before:] if not u.startswith("data:") and "tile.openstreetmap.org" not in u]
        check(f"[{vp}] „siau“ → pasiūlymas Šiauliai", not sug["hidden"] and sug["labels"][:1] == ["Šiauliai"], f"{sug}")
        check(f"[{vp}] miestų pasiūlymai be tinklo užklausų", not new_reqs and not t.photon_calls, f"{new_reqs[:3]}")
        await click(t, "#search-suggest .suggest-item")
        await asyncio.sleep(0.4)
        await tab_ready(t, "nearby")
        lab = await t.js("document.getElementById('loc-label').textContent")
        ncards = await t.js("document.querySelectorAll('#nearby-list .card:not(.skeleton)').length")
        check(f"[{vp}] pasirinkus Šiaulius – vieta ir kortelės", "Šiauliai" in lab and ncards > 0, f"label={lab!r} cards={ncards}")
        no_errors(t, f"[{vp}] miestų paieška")

        # ---- 5. Photon (mock) – tik submit, validacija, XSS
        await type_into(t, "#search-input", "Gedimino pr. 1")
        await asyncio.sleep(0.3)
        check(f"[{vp}] rašant Photon nekviečiamas (be autocomplete)", not t.photon_calls, f"{t.photon_calls}")
        await t.js("document.getElementById('search-form').requestSubmit(); true")
        await t.wait_for("!document.getElementById('search-suggest').hidden || document.getElementById('search-btn').textContent === 'Ieškoti'", 10)
        await asyncio.sleep(0.5)
        ph = await t.js("""({ labels: [...document.querySelectorAll('#search-suggest .suggest-label')].map((e) => e.textContent),
                              imgs: document.querySelectorAll('#search-suggest img').length, xss: !!window.__xss })""")
        check(f"[{vp}] Photon užklausa 1 su bbox ir limit=5",
              len(t.photon_calls) == 1 and "bbox=20.9,53.8,26.9,56.5" in t.photon_calls[0] and "limit=5" in t.photon_calls[0], f"{t.photon_calls}")
        check(f"[{vp}] Photon: tik LT ir skaitinės koordinatės (2 iš 4)", len(ph["labels"]) == 2 and not any("Berlin" in x or "Blogos" in x for x in ph["labels"]), f"{ph}")
        check(f"[{vp}] Photon: XSS neįvykdomas (tik textContent)", ph["imgs"] == 0 and not ph["xss"], f"{ph}")
        await click(t, "#search-suggest .suggest-item")
        await asyncio.sleep(0.4)
        await tab_ready(t, "nearby")
        no_errors(t, f"[{vp}] Photon paieška")
        await check_layout(t, f"[{vp}] po Photon paieškos")

        # ---- 6. nustatymai (v0.8.1): be adreso laukų, Spalvų režimas pirmas, 98, duomenų eilutė, „Išvalyti“
        await check_settings(t, f"[{vp}][statinis]")
        no_errors(t, f"[{vp}] nustatymai")
        await check_layout(t, f"[{vp}] nustatymai", nav=False)
        await click(t, "#sheet-close")
        await t.wait_for("document.getElementById('sheet').hidden", 5)

        # ---- 7. offline: latest.json iš localStorage
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&fuel=D")
        await tab_ready(t, "nearby")
        cache = await t.js("""(() => { const c = JSON.parse(localStorage.getItem('ks.static.latest') || 'null');
            return c ? { base: c.base, n: (c.data && c.data.stations || []).length, sv: c.data && c.data.schema_version, t: typeof c.fetchedAt } : null; })()""")
        n_valid = await t.js("KS.staticEngine.db.stations.length")
        INFO["n_valid"] = n_valid
        check(f"[{vp}] latest.json išsaugotas localStorage (ks.static.latest, visa LT)",
              bool(cache) and cache["base"] == base + "/data/" and cache["n"] == n_valid and n_valid >= 0.95 * len(latest["stations"]),
              f"{cache} valid={n_valid} latest={len(latest['stations'])}")
        online_titles = await t.js("[...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent)")
        t.take_errors()
        await t.call("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        await t.js("window.dispatchEvent(new Event('offline')); true")
        # „Šaltas“ variklis (kaip po programėlės paleidimo be ryšio): atmintis išvaloma, skaitoma iš localStorage
        cold = await t.js("""(async () => { const e = KS.staticEngine; e._state.base = ''; e._state.db = null; e._state.hist = null;
            const db = await e.getDb(KS.config.dataBase); const s = e.status();
            return { n: db.stations.length, fromCache: s.fromCache, loaded: s.loaded }; })()""")
        check(f"[{vp}] offline: variklis atkuria visą LT iš localStorage", cold["n"] == n_valid and cold["fromCache"] and cold["loaded"], f"{cold}")
        for f in ("95", "D"):
            await click(t, f"#fuel-seg .seg-btn[data-value=\"{f}\"]")
            await asyncio.sleep(0.4)
            await tab_ready(t, "nearby")
        off = await t.js("""({ titles: [...document.querySelectorAll('#nearby-list .card-title')].map((e) => e.textContent),
                               errors: document.querySelectorAll('#nearby-list .state-box.error').length,
                               banner: document.getElementById('status-banner').hidden ? '' : document.getElementById('status-text').textContent })""")
        check(f"[{vp}] offline: Artimiausios veikia iš talpyklos", off["titles"] == online_titles and off["errors"] == 0 and off["titles"], f"{off}")
        await click(t, ".bottom-nav .nav-btn[data-tab=cheapest]")
        st = await tab_ready(t, "cheapest")
        check(f"[{vp}] offline: Pigiausia LT skaičiuojama lokaliai", 0 < st["cards"] <= 10, f"{st}")
        await click(t, ".bottom-nav .nav-btn[data-tab=favorites]")
        st = await tab_ready(t, "favorites")
        check(f"[{vp}] offline: Mano degalinės", st["cards"] == 1, f"{st}")
        # bandymas atnaujinti offline -> lieka seni duomenys
        await click(t, "#status-retry")
        await asyncio.sleep(1.5)
        off2 = await t.js("""({ banner: document.getElementById('status-banner').hidden ? '' : document.getElementById('status-text').textContent,
                                cards: document.querySelectorAll('#favorites-list .card:not(.skeleton)').length })""")
        check(f"[{vp}] offline: „Atnaujinti“ nepavyksta, bet duomenys lieka", off2["cards"] == 1 and "išsaugoti" in off2["banner"], f"{off2}")
        no_errors(t, f"[{vp}] offline", ignore_network=True)
        await check_layout(t, f"[{vp}] offline")
        await t.call("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        await t.js("window.dispatchEvent(new Event('online')); true")
        await asyncio.sleep(0.5)
        t.take_errors(ignore_network=True)
    finally:
        await close_tab(browser_port, t, target)


def stats_requests(t: StaticTab) -> int:
    return sum(1 for u in t.requests if re.search(r"/data/stats\.json(\?|$)", u))


async def scenario_98_stats_static(browser_port: int, base: str, w: int, h: int, stats_doc: dict):
    print(f"\n=== 98 opcija ir LT statistika (statinis), ekranas {w}×{h} ===")
    t, target = await open_tab(browser_port)
    vp = f"{w}x{h}"
    try:
        await t.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
        await t.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        await t.call("Network.clearBrowserCache")
        t.requests.clear()
        await scenario_98_and_stats(t, base, vp, "statinis", errors=no_errors)
        api_calls = [u for u in t.requests if "/api/" in u and "/api/status" not in u]
        check(f"[{vp}][statinis] statistika be /api/* užklausų (tik ./data/stats.json)", not api_calls and stats_requests(t) >= 1,
              f"api={api_calls[:3]} stats.json={stats_requests(t)}")
        # Viename puslapio įkėlime stats.json parsiunčiamas 1 kartą (laikotarpio / kuro keitimas – iš atminties)
        await t.goto(f"{base}/?{VILNIUS}&tab=cheapest&fuel=D")
        await tab_ready(t, "cheapest")
        await base_e2e.lt_stats_ready(t, want_chart=True)
        n0 = stats_requests(t)
        for lab in ("7 d.", "30 d.", "1 m."):
            await t.js(f"[...document.querySelectorAll('#lt-stats .stats-days .seg-btn')].find((b) => b.textContent === {json.dumps(lab)}).click(); true")
            await asyncio.sleep(0.3)
            await base_e2e.lt_stats_ready(t, want_chart=True)
        await click(t, '#cheap-fuel-seg .seg-btn[data-value="95"]')
        await asyncio.sleep(0.3)
        await base_e2e.lt_stats_ready(t, want_chart=True)
        check(f"[{vp}][statinis] stats.json iš atminties keičiant laikotarpį / kurą", stats_requests(t) == n0,
              f"prieš={n0} po={stats_requests(t)}")
        # Rodoma reikšmė sutampa su stats.json (paskutinė D diena)
        await click(t, '#cheap-fuel-seg .seg-btn[data-value="D"]')
        await asyncio.sleep(0.3)
        await base_e2e.lt_stats_ready(t, want_chart=True)
        last = (stats_doc.get("fuels", {}).get("D") or [{}])[-1]
        shown = await t.js("(document.querySelector('#lt-stats .kpi-min .kpi-val') || {}).textContent || ''")
        exp = f"{last.get('min', 0):.3f}".replace(".", ",")
        check(f"[{vp}][statinis] Žemiausia = stats.json paskutinės dienos min ({exp})", shown.startswith(exp), f"rodoma={shown!r} stats={last}")
        no_errors(t, f"[{vp}][statinis] statistika")
    finally:
        await close_tab(browser_port, t, target)


STATS_BROKEN = [
    ("404", 404, b"not found"),
    ("sugadintas JSON", 200, b'{"schema_version": 1, "fuels": [1,'),
    ("schema_version 2", 200, b'{"schema_version": 2, "fuels": {}}'),
    ("NaN ir blogi įrašai", 200, json.dumps({"schema_version": 1, "fuels": {"D": [
        {"d": "2026-12-01", "min": "NaN", "max": 1.7, "avg": 1.6},
        {"d": "x", "min": 1.5, "max": 1.7, "avg": 1.6},
        {"d": "2026-12-02", "min": 1.9, "max": 1.7, "avg": 1.8}]}}).encode()),
]


async def scenario_stats_missing(browser_port: int, base: str):
    """stats.json 404 / sugadintas -> kortelė su gyvu šiandienos tašku iš latest.json (be grafiko), be klaidų."""
    print("\n=== stats.json nėra / sugadintas (360×800) ===")
    t, target = await open_tab(browser_port)
    try:
        await t.call("Emulation.setDeviceMetricsOverride", {"width": 360, "height": 800, "deviceScaleFactor": 2, "mobile": True})
        for name, code, body in STATS_BROKEN:
            label = f"[stats.json: {name}]"
            t.stats_override = None
            await t.goto(base + "/")
            await t.js("localStorage.clear(); true")
            t.take_errors()
            t.stats_override = (code, body)
            await t.goto(f"{base}/?{VILNIUS}&tab=cheapest&fuel=D")
            st = await tab_ready(t, "cheapest")
            s = await base_e2e.lt_stats_ready(t)
            check(f"{label} TOP sąrašas veikia", st["cards"] > 0, f"{st}")
            check(f"{label} kortelė rodo tik gyvą šiandienos tašką (be grafiko, su paaiškinimu)",
                  bool(s.get("exists")) and not s["hidden"] and not s["svg"] and "bent 2 dienas" in s["note"]
                  and len(s["kpis"]) == 3, f"{ {k: s.get(k) for k in ('hidden', 'svg', 'note', 'sub')} }")
            await check_layout(t, f"{label} Pigiausia LT")
            no_errors(t, f"{label} programa nelūžta", ignore_network=True, only_exc=True)
        t.stats_override = None
    finally:
        await close_tab(browser_port, t, target)


def corrupt_variants(latest: dict) -> list[tuple[str, bytes, str]]:
    """(pavadinimas, latest.json turinys, laukiamas elgesys: 'error' | 'skip')."""
    v2 = dict(latest, schema_version=2)
    bad = json.loads(json.dumps(latest))
    st = bad["stations"]
    # 1) koordinatė „NaN“ tekstu -> degalinė praleidžiama
    st[0]["lat"] = "NaN"
    # 2) kaina / laikas „NaN“ tekstu -> kaina null, degalinė lieka; 99 € ir neegzistuojanti data -> null
    for f in ("95", "D"):
        if st[1]["prices"].get(f):
            st[1]["prices"][f]["price"] = "NaN"
            st[1]["prices"][f]["updated_at"] = "NaN"
    st[2]["prices"]["D"] = {"price": 99.0, "prev_price": "Infinity", "price_diff": None, "updated_at": "2026-13-45T99:99:99Z"}
    # 3) dublikatas id ir neteisingas id
    st.append(dict(st[3]))
    st.append(dict(st[4], id="5"))
    return [
        ("schema_version 2", json.dumps(v2).encode(), "error"),
        ("NaN literalas (ne JSON)", b'{"schema_version": 1, "stations": [{"id": 1, "lat": NaN, "lon": 25.2}]}', "error"),
        ("tuščias stočių sąrašas", json.dumps(dict(latest, stations=[])).encode(), "error"),
        ("„NaN“ tekstu, dublikatai, blogi id", json.dumps(bad).encode(), "skip"),
    ]


async def scenario_corrupt(browser_port: int, base: str, latest: dict):
    print("\n=== Sugadintas latest.json (360×800) ===")
    t, target = await open_tab(browser_port)
    try:
        await t.call("Emulation.setDeviceMetricsOverride", {"width": 360, "height": 800, "deviceScaleFactor": 2, "mobile": True})
        ids = [s["id"] for s in latest["stations"]]
        for name, body, expect in corrupt_variants(latest):
            label = f"[sugadintas: {name}]"
            t.latest_override = None
            await t.goto(base + "/")
            await t.js("localStorage.clear(); true")
            t.take_errors()
            t.latest_override = body
            t.latest_fulfilled = 0
            await t.goto(f"{base}/?{VILNIUS}&tab=nearby&fuel=D")
            await t.wait_for("(() => { const l = document.getElementById('nearby-list'); return !l.querySelector('.skeleton') && "
                             "(l.querySelector('.card') || l.querySelector('.state-box')); })()", 20)
            await asyncio.sleep(0.8)
            s = await t.js("""({ kind: KS.config.mode.kind, cards: document.querySelectorAll('#nearby-list .card:not(.skeleton)').length,
                    err: [...document.querySelectorAll('#nearby-list .state-box')].map((e) => e.textContent.trim().slice(0, 160)),
                    banner: document.getElementById('status-banner').hidden ? '' : document.getElementById('status-text').textContent,
                    st: KS.staticEngine.status() })""")
            check(f"{label} mock pritaikytas", t.latest_fulfilled >= 1, f"fulfilled={t.latest_fulfilled}")
            if expect == "error":
                check(f"{label} rodoma aiški klaida (ne tuščias ekranas)",
                      s["cards"] == 0 and (s["err"] or s["banner"]) and bool(s["st"]["error"]), f"{s}")
                # kiti skirtukai irgi nelūžta
                for tab in ("map", "cheapest", "favorites"):
                    await click(t, f".bottom-nav .nav-btn[data-tab={tab}]")
                    await asyncio.sleep(1.2)
                await click(t, ".bottom-nav .nav-btn[data-tab=nearby]")
                await asyncio.sleep(0.5)
            else:
                check(f"{label} blogi įrašai praleisti, kiti rodomi", s["cards"] > 0 and not s["err"], f"{s}")
                eng = await t.js(f"""(() => {{ const db = KS.staticEngine.db;
                    const s1 = db.byId.get({ids[1]});
                    return {{ n: db.stations.length, hasFirst: db.byId.has({ids[0]}),
                              p1: s1 ? [s1.prices['95'], s1.prices['D']] : 'missing',
                              p2D: (db.byId.get({ids[2]}) || {{prices: {{}}}}).prices.D,
                              strId: db.stations.some((x) => typeof x.id !== 'number') }}; }})()""")
                check(f"{label} „NaN“ koordinatė – degalinė praleista; „NaN“ kaina – null; 99 € ir data 2026-13-45 atmesti",
                      eng["n"] == INFO.get("n_valid", len(ids)) - 1 and not eng["hasFirst"] and eng["p1"] == [None, None]
                      and eng["p2D"] is None and not eng["strId"], f"{eng}")
                await click(t, ".bottom-nav .nav-btn[data-tab=map]")
                await tab_ready(t, "map")
                await click(t, ".bottom-nav .nav-btn[data-tab=cheapest]")
                await tab_ready(t, "cheapest")
                await check_layout(t, f"{label} Pigiausia LT")
                await click(t, ".bottom-nav .nav-btn[data-tab=nearby]")
                await tab_ready(t, "nearby")
                await check_layout(t, f"{label} Artimiausios")
            no_errors(t, f"{label} programa nelūžta", only_exc=True)

        # Turint gerą talpyklą, atnaujinimas su sugadintu failu -> lieka seni duomenys
        label = "[sugadintas atnaujinimas su talpykla]"
        t.latest_override = None
        await t.goto(base + "/")
        await t.js("localStorage.clear(); true")
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby&fuel=D")
        await tab_ready(t, "nearby")
        good = await t.js("document.querySelectorAll('#nearby-list .card:not(.skeleton)').length")
        t.take_errors()
        t.latest_override = json.dumps(dict(latest, schema_version=2)).encode()
        await click(t, "#status-retry")
        await asyncio.sleep(1.5)
        await tab_ready(t, "nearby")
        s = await t.js("""({ cards: document.querySelectorAll('#nearby-list .card:not(.skeleton)').length,
                             toast: document.getElementById('toast').textContent,
                             st: KS.staticEngine.status() })""")
        check(f"{label} seni duomenys lieka, rodomas įspėjimas",
              s["cards"] == good and good > 0 and "netinkami" in (s["st"]["error"] or "") and "Nepavyko" in s["toast"], f"good={good} {s}")
        cache = await t.js("JSON.parse(localStorage.getItem('ks.static.latest')).data.schema_version")
        check(f"{label} talpykla neperrašyta blogais duomenimis", cache == 1, f"{cache}")
        no_errors(t, f"{label} programa nelūžta", only_exc=True)
        t.latest_override = None
    finally:
        await close_tab(browser_port, t, target)


# ----------------------------------------------- 8 etapas: saugojimo apsauga ir klaidos būsena
async def scenario_storage_guard(browser_port: int, base: str):
    print("\n=== Saugojimo apsauga: įsilaužę ks.apiBase / ks.dataBase / lastMode ===")
    t, target = await open_tab(browser_port)
    try:
        await t.goto(base + "/")
        await t.js("localStorage.clear(); KS.store.set('apiBase', 'http://evil.example'); KS.store.set('dataBase', 'https://evil.example/data'); true")
        await t.goto(f"{base}/?{VILNIUS}&tab=nearby")
        await tab_ready(t, "nearby")
        m = await t.js("({kind: KS.config.mode.kind, source: KS.config.mode.source, dataBase: KS.config.mode.dataBase, apiBase: KS.config.apiBase})")
        keys = await t.js("({ a: localStorage.getItem('ks.apiBase'), d: localStorage.getItem('ks.dataBase') })")
        check("[apsauga] ks.apiBase/ks.dataBase=evil → režimas vis tiek static/local su numatytuoju dataBase",
              m["kind"] == "static" and m["source"] == "local" and m["dataBase"] == base + "/data/" and m["apiBase"] == "", f"{m}")
        check("[apsauga] ks.apiBase ir ks.dataBase raktai išvalyti (purgeLegacyKeys)", keys["a"] is None and keys["d"] is None, f"{keys}")
        check("[apsauga] nė viena užklausa nenukreipiama į evil.example", not any("evil.example" in u for u in t.requests),
              f"{[u for u in t.requests if 'evil' in u][:3]}")
        t.take_errors()

        # lastMode su svetimu adresu – offline neturi būti naudojamas (source 'origin', 'user', 'local')
        for last in ({"kind": "api", "apiBase": "https://evil.example", "dataBase": "", "source": "origin"},
                     {"kind": "static", "apiBase": "", "dataBase": "https://evil.example/data", "source": "user"},
                     {"kind": "static", "apiBase": "", "dataBase": "https://evil.example/data", "source": "local"}):
            await t.js(f"KS.store.set('lastMode', {json.dumps(last)}); true")
            await t.call("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
            try:
                r = await t.js("(async () => { const m = await KS.config.resolveMode(); return { kind: m.kind, apiBase: m.apiBase, dataBase: m.dataBase }; })()")
            finally:
                await t.call("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
            check(f"[apsauga] offline lastMode {last['source']}/{last['kind']} evil – nenaudojamas",
                  r["kind"] == "none" and "evil" not in (r["apiBase"] + r["dataBase"]), f"lastMode={last} → {r}")
        await t.js("KS.store.remove('lastMode'); localStorage.clear(); true")
        no_errors(t, "[apsauga]", ignore_network=True)
    finally:
        await close_tab(browser_port, t, target)


async def scenario_no_source(browser_port: int, base_nodata: str):
    """Statinis serveris BE data/: nėra šaltinio -> klaidos būsena, nustatymai neatsidaro automatiškai."""
    print("\n=== Nėra duomenų šaltinio (serveris be data/) ===")
    t, target = await open_tab(browser_port)
    try:
        await t.goto(base_nodata + "/")
        await t.js("localStorage.clear(); true")
        t.take_errors()
        await t.goto(f"{base_nodata}/?{VILNIUS}&tab=nearby")
        await t.wait_for("!!document.querySelector('.state-box.error')", 15)
        await asyncio.sleep(1.0)
        st = await t.js("""({
            sheetHidden: document.getElementById('sheet').hidden,
            mode: KS.config.mode.kind,
            text: (document.querySelector('.state-box.error .state-text') || {}).textContent,
            btns: [...document.querySelectorAll('.state-box.error button')].map((b) => b.textContent.trim()),
        })""")
        check("[nėra šaltinio] mode.kind = none ir nustatymai NEatsidaro automatiškai", st["mode"] == "none" and st["sheetHidden"], f"{st}")
        check("[nėra šaltinio] klaidos būsena su tekstu „Duomenys laikinai nepasiekiami…“",
              st["text"] == "Duomenys laikinai nepasiekiami. Patikrinkite interneto ryšį ir bandykite dar kartą.", f"{st}")
        check("[nėra šaltinio] klaidos būsenos mygtukai: tik „Bandyti dar kartą“ (be „⚙ Nustatymai“)",
              st["btns"] == ["Bandyti dar kartą"], f"{st}")
        await t.js("document.querySelector('.state-box.error button').click(); true")
        await asyncio.sleep(1.5)
        st2 = await t.js("({ err: !!document.querySelector('.state-box.error'), hidden: document.getElementById('sheet').hidden, mode: KS.config.mode.kind })")
        check("[nėra šaltinio] „Bandyti dar kartą“ – klaida lieka, nustatymai neatsidaro", st2["err"] and st2["hidden"] and st2["mode"] == "none", f"{st2}")
        exc = [e for e in t.take_errors() if e.startswith("EXC")]
        check("[nėra šaltinio] be neapdorotų JS išimčių", not exc, "; ".join(exc[:3]))
    finally:
        await close_tab(browser_port, t, target)


async def run_all(base: str, chrome: str, browser_port: int, profile: str, latest: dict, stats_doc: dict, base_nodata: str):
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
                await scenario_viewport(browser_port, base, w, h, latest)
            except Exception as exc:  # noqa: BLE001
                check(f"[{w}x{h}] scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
            try:
                await scenario_98_stats_static(browser_port, base, w, h, stats_doc)
            except Exception as exc:  # noqa: BLE001
                check(f"[{w}x{h}] 98/statistikos (statinis) scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
        for name, fn, args in (("apsauga", scenario_storage_guard, (browser_port, base)),
                               ("nėra šaltinio", scenario_no_source, (browser_port, base_nodata))):
            try:
                await fn(*args)
            except Exception as exc:  # noqa: BLE001
                check(f"[{name}] scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
        try:
            await scenario_stats_missing(browser_port, base)
        except Exception as exc:  # noqa: BLE001
            check("[stats.json nėra] scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
        try:
            await scenario_corrupt(browser_port, base, latest)
        except Exception as exc:  # noqa: BLE001
            check("[sugadintas latest.json] scenarijus baigtas be išimčių", False, f"{type(exc).__name__}: {exc}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)


def build_site(site: Path, db: str) -> dict:
    site.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "frontend", site, dirs_exist_ok=True)
    data = site / "data"
    data.mkdir(exist_ok=True)
    r = subprocess.run([sys.executable, "-m", "backend.export_static", "--out", str(data), "--db", db],
                       cwd=ROOT, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
    if r.returncode != 0:
        raise RuntimeError(f"export_static kodas {r.returncode}: {r.stderr[-500:]}")
    return json.loads((data / "latest.json").read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--site", default=DEFAULT_SITE)
    ap.add_argument("--port", type=int, default=8768)
    ap.add_argument("--chrome-port", type=int, default=9348)
    args = ap.parse_args()

    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        print("SKIP: Chrome nerastas")
        return 0
    if not os.path.isfile(args.db):
        print(f"SKIP: DB nerasta: {args.db}")
        return 0

    site = Path(args.site)
    work = tempfile.mkdtemp(prefix="ks-e2e-static-", dir=os.environ.get("TMPDIR", SCRATCH))
    # Reali DB nekeičiama (export_static įrašo daily_stats): eksportuojame iš kopijos su kelių dienų statistika.
    db_copy = os.path.join(work, "api_e2e.db")
    info = prepare_db_copy(args.db, db_copy)
    print(f"DB kopija {db_copy}: daily_stats={info['fuels']} šiandien={info['today']}")
    latest = build_site(site, db_copy)
    stats_doc = json.loads((site / "data" / "stats.json").read_text(encoding="utf-8"))
    n_days = {f: len(v) for f, v in stats_doc["fuels"].items()}
    check("stats.json sukurtas: D ir 95 – ≥2 dienos, LPG – 1 diena",
          n_days.get("D") == STATS_PAST_DAYS + 1 and n_days.get("95") == STATS_PAST_DAYS + 1 and n_days.get("LPG") == 1, f"{n_days}")
    print(f"Svetainė {site}: {len(latest['stations'])} degalinių, {len(latest['cities'])} miestų")
    log_path = os.path.join(work, "http.log")
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-m", "http.server", str(args.port), "--bind", "127.0.0.1",
                                   "--directory", str(site)],
                                  stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    base = f"http://127.0.0.1:{args.port}"
    # Antras statinis serveris be data/ (nėra duomenų šaltinio scenarijui)
    site_nodata = os.path.join(work, "site_nodata")
    shutil.copytree(ROOT / "frontend", site_nodata, ignore=shutil.ignore_patterns("data"))
    base_nodata = f"http://127.0.0.1:{args.port + 1}"
    with open(os.path.join(work, "http_nodata.log"), "w") as log2:
        server2 = subprocess.Popen([sys.executable, "-m", "http.server", str(args.port + 1), "--bind", "127.0.0.1",
                                    "--directory", site_nodata], stdout=log2, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        wait_http(base + "/data/latest.json", 20)
        wait_http(base_nodata + "/index.html", 20)
        asyncio.run(run_all(base, chrome, args.chrome_port, os.path.join(work, "chrome-profile"), latest, stats_doc, base_nodata))
    finally:
        for srv in (server, server2):
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(srv.pid, signal.SIGKILL)

    return report(f"http log: {log_path}", "E2E (statinis)")


if __name__ == "__main__":
    _ = base_e2e, JS_TAB_STATE
    sys.exit(main())
