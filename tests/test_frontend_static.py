"""3 etapas: frontend statinė patikra (be naršyklės).

- `node --check` visiems frontend/js/*.js (praleidžiama, jei nėra node);
- index.html nurodo tik lokalius script/css failus, ir jie egzistuoja;
- JS kode nėra nesaugaus HTML įterpimo (innerHTML / insertAdjacentHTML / document.write / eval);
- 4 bottom nav skirtukai, Waze / Google Maps URL šablonai pagal specifikaciją;
- FastAPI pateikia `/` (index.html) ir statinius failus;
- tests/js/format.test.mjs (node) – formatavimo funkcijos.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
JS_DIR = FRONTEND / "js"
INDEX = FRONTEND / "index.html"
JS_FILES = sorted(JS_DIR.glob("*.js"))
NODE = shutil.which("node")

needs_node = pytest.mark.skipif(NODE is None, reason="node nerastas sistemoje")


class _RefParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts: list[str | None] = []
        self.styles: list[str] = []
        self.links: list[dict] = []
        self.inline_scripts = 0
        self.nav_buttons: list[dict] = []
        self.ids: list[str] = []
        self._in_nav = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.append(a["id"])
        if tag == "script":
            self.scripts.append(a.get("src"))
            if not a.get("src"):
                self.inline_scripts += 1
        elif tag == "link":
            self.links.append(a)
            if (a.get("rel") or "").lower() == "stylesheet":
                self.styles.append(a.get("href") or "")
        elif tag == "nav" and "bottom-nav" in (a.get("class") or ""):
            self._in_nav = True
        elif tag == "button" and self._in_nav:
            self.nav_buttons.append(a)

    def handle_endtag(self, tag):
        if tag == "nav":
            self._in_nav = False


@pytest.fixture(scope="module")
def html() -> str:
    return INDEX.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def parsed(html) -> _RefParser:
    p = _RefParser()
    p.feed(html)
    return p


def _is_remote(url: str) -> bool:
    return bool(re.match(r"^\s*(https?:)?//", url, re.I))


# --------------------------------------------------------------------------
# JS sintaksė
# --------------------------------------------------------------------------
def test_js_files_present():
    names = {p.name for p in JS_FILES}
    assert {"build_config.js", "config.js", "format.js", "static_engine.js", "api.js", "ui.js", "map.js", "app.js"} <= names


@needs_node
@pytest.mark.parametrize("js", JS_FILES, ids=lambda p: p.name)
def test_node_check_syntax(js):
    r = subprocess.run([NODE, "--check", str(js)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"{js.name}: {r.stderr}"


@needs_node
def test_node_check_vendor_leaflet():
    leaflet = FRONTEND / "vendor" / "leaflet" / "leaflet.js"
    assert leaflet.is_file()
    r = subprocess.run([NODE, "--check", str(leaflet)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


@needs_node
def test_static_engine_unit_tests():
    r = subprocess.run([NODE, str(ROOT / "tests" / "js" / "static_engine.test.mjs")],
                       capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 nepavyko" in r.stdout


@needs_node
def test_format_js_unit_tests():
    r = subprocess.run([NODE, str(ROOT / "tests" / "js" / "format.test.mjs")],
                       capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 nepavyko" in r.stdout


# --------------------------------------------------------------------------
# index.html nuorodos
# --------------------------------------------------------------------------
def test_only_local_scripts_and_styles(parsed):
    assert parsed.scripts, "index.html neturi <script>"
    assert parsed.inline_scripts == 0, "inline <script> (CSP: script-src 'self')"
    for src in parsed.scripts:
        assert not _is_remote(src), f"išorinis script: {src}"
    for href in parsed.styles:
        assert not _is_remote(href), f"išorinis stylesheet: {href}"
    for link in parsed.links:
        href = link.get("href") or ""
        assert not _is_remote(href), f"išorinis <link>: {href}"


def test_no_http_cdn_anywhere_in_html(html):
    # Jokių CDN (unpkg, jsdelivr, cdnjs ...) ar http(s) šaltinių src/href atributuose.
    for m in re.finditer(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", html, re.I):
        assert not _is_remote(m.group(1)), m.group(0)
    assert not re.search(r"unpkg|jsdelivr|cdnjs|googleapis|cloudflare", html, re.I)


def test_referenced_files_exist(parsed):
    refs = [s for s in parsed.scripts if s] + parsed.styles
    assert "vendor/leaflet/leaflet.js" in refs and "vendor/leaflet/leaflet.css" in refs
    for ref in refs:
        p = FRONTEND / ref.split("?")[0]
        assert p.is_file(), f"nerastas failas: {ref}"
    # Visi js/*.js failai įtraukti į index.html
    included = {Path(s).name for s in parsed.scripts if s and s.startswith("js/")}
    assert included == {p.name for p in JS_FILES}


def test_script_order(parsed):
    order = [Path(s).name for s in parsed.scripts if s]
    assert order[0] == "leaflet.js"
    assert order.index("config.js") < order.index("format.js") < order.index("ui.js") < order.index("app.js")
    assert order[-1] == "app.js"


def test_css_has_no_remote_urls():
    for css in list((FRONTEND / "css").glob("*.css")):
        text = css.read_text(encoding="utf-8")
        for m in re.finditer(r"url\(\s*['\"]?([^'\")]+)", text):
            assert not _is_remote(m.group(1)), f"{css.name}: {m.group(0)}"
        assert not re.search(r"@import\s+(url\()?\s*['\"]?(https?:)?//", text), css.name


def test_leaflet_images_present():
    img = FRONTEND / "vendor" / "leaflet" / "images"
    for name in ("marker-icon.png", "marker-shadow.png", "layers.png"):
        assert (img / name).is_file(), name


def test_viewport_and_lang(html):
    assert '<html lang="lt">' in html
    assert re.search(r'<meta name="viewport" content="[^"]*width=device-width', html)


def test_unique_ids(parsed):
    dup = {i for i in parsed.ids if parsed.ids.count(i) > 1}
    assert not dup, f"pasikartojantys id: {dup}"


# --------------------------------------------------------------------------
# Saugumas: jokio HTML įterpimo iš kintamųjų
# --------------------------------------------------------------------------
_COMMENT_LINE = re.compile(r"^\s*(//|\*|/\*)")
UNSAFE = [
    (re.compile(r"\.(innerHTML|outerHTML)\s*\+?="), "innerHTML/outerHTML priskyrimas"),
    (re.compile(r"\binsertAdjacentHTML\s*\("), "insertAdjacentHTML"),
    (re.compile(r"\bdocument\.write(ln)?\s*\("), "document.write"),
    (re.compile(r"\beval\s*\("), "eval"),
    (re.compile(r"\bnew\s+Function\s*\("), "new Function"),
    (re.compile(r"\bcreateContextualFragment\s*\("), "createContextualFragment"),
    (re.compile(r"setTimeout\s*\(\s*['\"`]"), "setTimeout su eilute"),
]


@pytest.mark.parametrize("js", JS_FILES, ids=lambda p: p.name)
def test_no_unsafe_html_sinks(js):
    bad = []
    for no, line in enumerate(js.read_text(encoding="utf-8").splitlines(), 1):
        if _COMMENT_LINE.match(line):
            continue  # komentarai
        for rx, what in UNSAFE:
            if rx.search(line):
                bad.append(f"{js.name}:{no}: {what}: {line.strip()[:120]}")
    assert not bad, "\n".join(bad)


def test_external_links_have_noopener():
    for js in JS_FILES:
        text = js.read_text(encoding="utf-8")
        for m in re.finditer(r"target:\s*'_blank'[^}]*", text):
            assert "noopener" in m.group(0), f"{js.name}: {m.group(0)[:120]}"


# --------------------------------------------------------------------------
# Struktūra pagal specifikaciją
# --------------------------------------------------------------------------
def test_bottom_nav_has_four_tabs(parsed, html):
    tabs = [b.get("data-tab") for b in parsed.nav_buttons]
    assert tabs == ["nearby", "map", "cheapest", "favorites"]
    for t in tabs:
        assert f'id="panel-{t}"' in html, f"nėra panelės panel-{t}"
    for label in ("Artimiausios", "Žemėlapis", "Pigiausia LT", "Mano degalinės"):
        assert f"<span>{label}</span>" in html


def test_dark_mode_support():
    css = (FRONTEND / "css" / "app.css").read_text(encoding="utf-8")
    assert re.search(r"prefers-color-scheme:\s*dark", css)


def test_navigation_url_templates():
    app_js = (JS_DIR / "app.js").read_text(encoding="utf-8")
    assert "'https://waze.com/ul?ll=' + ll + '&navigate=yes'" in app_js
    assert "'https://www.google.com/maps/dir/?api=1&destination=' + ll" in app_js


def _navlinks_js() -> str:
    app_js = (JS_DIR / "app.js").read_text(encoding="utf-8")
    m = re.search(r"function navLinks\(s\) \{.*?\n  \}\n", app_js, re.S)
    assert m, "navLinks() nerasta app.js"
    return m.group(0)


def _run_navlinks(body: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, "-e", _navlinks_js() + body], capture_output=True, text=True, timeout=30)


@needs_node
def test_navigation_urls_generated_by_navlinks():
    """navLinks() logika (iškirpta iš app.js) duoda tikslius specifikacijos URL."""
    r = _run_navlinks("""
const r = navLinks({lat: 54.6872, lon: 25.2797});
const ok = r.waze === 'https://waze.com/ul?ll=54.687200,25.279700&navigate=yes'
  && r.gmaps === 'https://www.google.com/maps/dir/?api=1&destination=54.687200,25.279700'
  && navLinks({lat: 'x', lon: 25}) === null && navLinks({lat: 91, lon: 25}) === null
  && navLinks({}) === null;
console.log(JSON.stringify(r));
process.exit(ok ? 0 : 1);
""")
    assert r.returncode == 0, r.stdout + r.stderr


@needs_node
def test_navlinks_rejects_null_coordinates():
    r = _run_navlinks("""
const bad = [{lat: null, lon: 25}, {lat: 54.6, lon: null}, {lat: '', lon: ''}, {lat: true, lon: 25}];
const res = bad.map(navLinks);
console.log(JSON.stringify(res));
process.exit(res.every((x) => x === null) ? 0 : 1);
""")
    assert r.returncode == 0, r.stdout + r.stderr


def test_config_spec_options():
    cfg = (JS_DIR / "config.js").read_text(encoding="utf-8")
    assert "FUELS: ['95', '98', 'D', 'LPG']" in cfg
    assert "RADII: [3, 5, 10, 25]" in cfg
    for label in ("Pigiausios", "Artimiausios", "Naujausios"):
        assert f"label: '{label}'" in cfg
    for city in ("Vilnius", "Kaunas", "Klaipėda", "Šiauliai", "Panevėžys"):
        assert f"name: '{city}'" in cfg


# --------------------------------------------------------------------------
# FastAPI statiniai failai
# --------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KURO_DB_PATH", str(tmp_path / "fe.db"))
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    with TestClient(main.create_app(), client=("127.0.0.1", 50001)) as c:
        yield c


def test_root_serves_index(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.text == INDEX.read_text(encoding="utf-8")
    r2 = client.get("/index.html")
    assert r2.status_code == 200 and "Kuro Kainos" in r2.text


@pytest.mark.parametrize("path,ctype", [
    ("js/config.js", "javascript"),
    ("js/format.js", "javascript"),
    ("js/api.js", "javascript"),
    ("js/ui.js", "javascript"),
    ("js/map.js", "javascript"),
    ("js/app.js", "javascript"),
    ("css/app.css", "text/css"),
    ("vendor/leaflet/leaflet.js", "javascript"),
    ("vendor/leaflet/leaflet.css", "text/css"),
    ("vendor/leaflet/images/marker-icon.png", "image/png"),
])
def test_static_files_served(client, path, ctype):
    r = client.get("/" + path)
    assert r.status_code == 200, path
    assert ctype in r.headers["content-type"]
    assert r.content == (FRONTEND / path).read_bytes()
    assert r.headers.get("x-content-type-options") == "nosniff"


def test_missing_static_is_404_and_api_not_shadowed(client):
    assert client.get("/js/nera.js").status_code == 404
    r = client.get("/api/nera-tokio")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert client.get("/api/status").status_code == 200


def test_no_path_traversal(client):
    for p in ("/../backend/main.py", "/%2e%2e/backend/main.py", "/js/..%2f..%2fbackend%2fmain.py"):
        r = client.get(p)
        assert r.status_code in (400, 404), p
        assert "create_app" not in r.text



# --------------------------------------------------------------------------
# 5 etapas: QA (serverio adreso validacija, CSP)
# --------------------------------------------------------------------------
def _run_config(body: str) -> subprocess.CompletedProcess:
    cfg = (JS_DIR / "config.js").read_text(encoding="utf-8")
    prelude = ("globalThis.window = {location: {protocol: 'http:', hostname: 'localhost', port: '', "
               "origin: 'http://localhost', href: 'http://localhost/'}}; "
               "globalThis.localStorage = {getItem: () => null, setItem() {}, removeItem() {}};\n")
    return subprocess.run([NODE, "-e", prelude + cfg + "\nconst c = window.KS.config;\n" + body],
                          capture_output=True, text=True, timeout=30)


@needs_node
def test_api_base_http_only_for_local_networks():
    r = _run_config("""
const ok = ['http://192.168.1.10:8000', 'http://10.0.0.5:8000/', 'http://172.20.1.1', 'http://100.101.102.103:8000',
  'http://localhost:8000', 'http://127.0.0.1:8000/api', 'http://kompiuteris.local:8000', 'https://kuras.example.lt'];
const bad = ['http://kuras.example.lt', 'http://8.8.8.8:8000', 'http://172.32.0.1', 'http://100.128.0.1', 'ftp://x', 'javascript:alert(1)'];
const res = {ok: ok.map((u) => c.normalizeApiBase(u).ok), bad: bad.map((u) => c.normalizeApiBase(u))};
console.log(JSON.stringify(res));
const pass = res.ok.every(Boolean) && res.bad.every((x) => !x.ok)
  && c.normalizeApiBase('http://kuras.example.lt').ok === false
  && c.normalizeApiBase('http://127.0.0.1:8000/api').value === 'http://127.0.0.1:8000';
process.exit(pass ? 0 : 1);
""")
    assert r.returncode == 0, r.stdout + r.stderr


def _csp(html: str) -> str:
    m = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert m, "CSP <meta> nerasta"
    return m.group(1)


def test_csp_directives(html):
    csp = {d.split()[0]: d.split()[1:] for d in (x.strip() for x in _csp(html).split(";")) if d}
    assert csp["connect-src"] == ["'self'", "http:", "https:"]
    assert csp["form-action"] == ["'none'"]
    assert csp["frame-src"] == ["'none'"]
    assert csp["object-src"] == ["'none'"] and csp["base-uri"] == ["'none'"]
    assert csp["script-src"] == ["'self'"]


def test_pages_workflow_sed_strips_http_from_connect_src(tmp_path, html):
    """deploy-pages.yml sed komanda (kopijoje) pašalina http: iš connect-src."""
    sed = shutil.which("sed")
    if not sed:
        pytest.skip("nėra sed")
    copy = tmp_path / "index.html"
    copy.write_text(html, encoding="utf-8")
    r = subprocess.run([sed, "-E", "-i", r's/(connect-src[^;"]*) http:([ ;"])/\1\2/', str(copy)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    csp = _csp(copy.read_text(encoding="utf-8"))
    assert "connect-src 'self' https:;" in csp, csp
    assert not re.search(r'connect-src[^;"]* http:[ ;"]', csp)


# ---------------------------------------------- 8 etapas (v0.8.1): supaprastinti Nustatymai ir versijos
FORBIDDEN_UI_TOKENS = ["data-input", "api-input", "Tailscale", "192.168.1.10", "Grįžti prie numatytojo"]


@pytest.mark.parametrize("token", FORBIDDEN_UI_TOKENS)
def test_frontend_js_has_no_manual_address_ui(token):
    """Rankinio API/duomenų adreso įvedimo UI pašalintas – nei vienas frontend/js/*.js jo nebeturi."""
    hits = [p.name for p in JS_FILES if token in p.read_text(encoding="utf-8")]
    assert not hits, f"„{token}“ rasta: {hits}"


def test_legacy_mode_helpers_removed():
    """Pašalintos nebenaudojamos funkcijos ir raktai (modeLabel, setDataBase, setApiBase, savedDataBase, modeBox)."""
    src = "\n".join(p.read_text(encoding="utf-8") for p in JS_FILES)
    for name in ("modeLabel", "setDataBase", "setApiBase", "savedDataBase", "mode-box", "mode-where"):
        assert name not in src, f"liko {name}"


def _version_from_files():
    import json
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
    cfg = re.search(r"VERSION:\s*'([^']+)'", (JS_DIR / "config.js").read_text(encoding="utf-8")).group(1)
    gradle = (ROOT / "android" / "app" / "build.gradle").read_text(encoding="utf-8")
    vname = re.search(r'versionName\s+"([^"]+)"', gradle).group(1)
    vcode = int(re.search(r"versionCode\s+(\d+)", gradle).group(1))
    return pkg, cfg, vname, vcode


def test_versions_are_in_sync_0_8_1():
    pkg, cfg, vname, vcode = _version_from_files()
    assert pkg == cfg == vname == "0.8.1", f"package.json={pkg} config.js={cfg} versionName={vname}"
    assert vcode == 10, f"versionCode={vcode}"


def test_about_line_shows_version_from_config():
    """Nustatymų „Apie“ eilutė naudoja cfg.VERSION (ne įrašytą tekstą)."""
    app = (JS_DIR / "app.js").read_text(encoding="utf-8")
    assert "'Kuro Kainos ' + cfg.VERSION" in app


def _run_resolve(last_mode: dict | None) -> dict:
    """config.js resolveMode() offline (fetch visada atmeta), su įsilaužusiu ks.lastMode localStorage'e."""
    import json as _json
    cfg = (JS_DIR / "config.js").read_text(encoding="utf-8")
    stored = {"ks.lastMode": _json.dumps(last_mode)} if last_mode is not None else {}
    prelude = ("globalThis.window = {location: {protocol: 'http:', hostname: 'localhost', port: '', "
               "origin: 'http://localhost', href: 'http://localhost/'}};\n"
               f"const __store = {_json.dumps(stored)};\n"
               "globalThis.localStorage = {getItem: (k) => (k in __store ? __store[k] : null), setItem() {}, removeItem() {}};\n"
               "globalThis.fetch = () => Promise.reject(new TypeError('offline'));\n")
    body = ("(async () => { const m = await window.KS.config.resolveMode(); "
            "console.log(JSON.stringify({kind: m.kind, apiBase: m.apiBase, dataBase: m.dataBase})); })().catch((e) => { console.log('ERR ' + e); process.exit(2); });")
    r = subprocess.run([NODE, "-e", prelude + cfg + "\n" + body], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    return _json.loads(r.stdout.strip().splitlines()[-1])


@needs_node
@pytest.mark.parametrize("last", [
    {"kind": "api", "apiBase": "https://evil.example", "dataBase": "", "source": "origin"},
    {"kind": "static", "apiBase": "", "dataBase": "https://evil.example/data", "source": "user"},
    {"kind": "static", "apiBase": "", "dataBase": "https://evil.example/data", "source": "local"},
    {"kind": "static", "apiBase": "", "dataBase": "https://evil.example/data", "source": "build"},
])
def test_offline_untrusted_last_mode_not_used(last):
    """Svetimas lastMode (ar source 'user') offline neturi būti naudojamas – režimas 'none'."""
    res = _run_resolve(last)
    assert res["kind"] == "none" and "evil" not in (res["apiBase"] + res["dataBase"]), res


@needs_node
def test_offline_last_mode_ignored_without_any_stored_mode():
    assert _run_resolve(None)["kind"] == "none"
