"""scripts/set_default_url.py – numatytojo HTTPS duomenų URL įkepimas į build_config.js.

Tikrasis frontend/js/build_config.js NElieiamas: visada naudojamas --out į tmp_path.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "set_default_url.py"
REPO_BUILD_CONFIG = ROOT / "frontend" / "js" / "build_config.js"
NODE = shutil.which("node")


def run(tmp_path: Path, *args: str, env_url: str | None = None) -> tuple[subprocess.CompletedProcess, Path]:
    out = tmp_path / "build_config.js"
    env = {k: v for k, v in os.environ.items() if k != "KURO_DEFAULT_DATA_URL"}
    if env_url is not None:
        env["KURO_DEFAULT_DATA_URL"] = env_url
    r = subprocess.run([sys.executable, str(SCRIPT), "--out", str(out), *args],
                       capture_output=True, text=True, env=env, timeout=30)
    return r, out


def baked(out: Path) -> str:
    """Grąžina DEFAULT_DATA_URL reikšmę, interpretuotą kaip JS (per node), arba regex atsarginiu būdu."""
    text = out.read_text(encoding="utf-8")
    if NODE:
        js = ("const fs=require('fs');const window={};" + "eval(fs.readFileSync(process.argv[1],'utf8'));"
              "process.stdout.write(JSON.stringify(window.KS_BUILD))")
        r = subprocess.run([NODE, "-e", js, str(out)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        import json
        return json.loads(r.stdout)["DEFAULT_DATA_URL"]
    m = re.search(r"DEFAULT_DATA_URL: (.*),\n", text)
    assert m
    return m.group(1)


@pytest.fixture(autouse=True)
def _repo_file_untouched():
    before = REPO_BUILD_CONFIG.read_bytes()
    yield
    assert REPO_BUILD_CONFIG.read_bytes() == before, "tikrasis frontend/js/build_config.js buvo pakeistas!"


# ------------------------------------------------------------- priimami adresai
@pytest.mark.parametrize("url, expected", [
    ("https://vardas.github.io/kuro-sargas/data", "https://vardas.github.io/kuro-sargas/data/"),
    ("https://vardas.github.io/kuro-sargas/data/", "https://vardas.github.io/kuro-sargas/data/"),
    ("https://vardas.github.io/kuro-sargas/data/latest.json", "https://vardas.github.io/kuro-sargas/data/"),
    ("https://example.vercel.app/latest.json", "https://example.vercel.app/"),
    ("https://example.vercel.app", "https://example.vercel.app/"),
    ("  https://x.example/data  ", "https://x.example/data/"),
    ("http://192.168.1.10", "http://192.168.1.10/"),
    ("http://192.168.1.10:8080/data/latest.json", "http://192.168.1.10:8080/data/"),
    ("http://10.0.0.5/data", "http://10.0.0.5/data/"),
    ("http://localhost:8768/data", "http://localhost:8768/data/"),
    ("http://127.0.0.1/data", "http://127.0.0.1/data/"),
])
def test_accepted_urls(tmp_path, url, expected):
    r, out = run(tmp_path, "--url", url)
    assert r.returncode == 0, r.stderr
    assert baked(out) == expected


def test_env_variable_used(tmp_path):
    r, out = run(tmp_path, env_url="https://env.example/kuro/data")
    assert r.returncode == 0, r.stderr
    assert baked(out) == "https://env.example/kuro/data/"


def test_url_arg_overrides_env(tmp_path):
    r, out = run(tmp_path, "--url", "https://arg.example/data", env_url="https://env.example/data")
    assert r.returncode == 0
    assert baked(out) == "https://arg.example/data/"


# ------------------------------------------------------------- atmetami adresai
@pytest.mark.parametrize("url", [
    "http://vardas.github.io/kuro-sargas/data",        # http viešam host'ui
    "http://example.com",
    "http://8.8.8.8/data",                             # viešas IP
    "http://192.168.1.10.evil.example/data",           # „privatus“ tik iš pažiūros
    "http://localhost.evil.example/data",
    "https://user:pass@vardas.github.io/data",         # kredencialai
    "https://user@vardas.github.io/data",
    "https://vardas.github.io/data?x=1",               # ?
    "https://vardas.github.io/data#frag",              # #
    "ftp://vardas.github.io/data",
    "javascript:alert(1)",
    "file:///etc/passwd",
    "data:text/html,<script>alert(1)</script>",
    "https:///nohost",
    "https://" + "a" * 300 + ".example/",
])
def test_rejected_urls_exit_2(tmp_path, url):
    r, out = run(tmp_path, "--url", url)
    assert r.returncode == 2, (url, r.returncode, r.stdout, r.stderr)
    assert "netinkamas adresas" in r.stderr
    assert not out.exists(), "atmetus adresą failas neturi būti sukurtas/perrašytas"


@pytest.mark.parametrize("url", ["https://vardas.github.io/data?", "https://vardas.github.io/data#"])
def test_empty_query_or_fragment_never_baked(tmp_path, url):
    """Tuščias „?“ / „#“ urlsplit'e nėra query/fragment – priimtina, jei tik jie neįkepami."""
    r, out = run(tmp_path, "--url", url)
    if r.returncode == 2:
        return
    assert r.returncode == 0
    v = baked(out)
    assert "?" not in v and "#" not in v and v == "https://vardas.github.io/data/"


def test_rejected_does_not_overwrite_existing(tmp_path):
    r, out = run(tmp_path, "--url", "https://good.example/data")
    assert r.returncode == 0
    before = out.read_bytes()
    r, _ = run(tmp_path, "--url", "http://evil.example/data")
    assert r.returncode == 2
    assert out.read_bytes() == before


def test_rejected_env_exit_2(tmp_path):
    r, out = run(tmp_path, env_url="http://public.example/data")
    assert r.returncode == 2
    assert not out.exists()


# ------------------------------------------------------------- injekcija
@pytest.mark.parametrize("url", [
    "https://x.example/</script><script>alert(1)</script>/data",
    "https://x.example/a'b\"c/data",
    "https://x.example/a\\b/data",
    "https://x.example/%3C/script%3E/data",
    "https://x.example/  /data",
    "https://x.example/ą/č/data",
])
def test_no_script_injection(tmp_path, url):
    r, out = run(tmp_path, "--url", url)
    if r.returncode == 2:
        return  # atmesti – taip pat saugu
    assert r.returncode == 0, r.stderr
    text = out.read_text(encoding="utf-8")
    assert "</script" not in text.lower()
    assert "<" not in text.split("window.KS_BUILD", 1)[1], "reikšmėje negali būti neužkoduoto '<'"
    assert text.isascii() or " " not in text
    # Tik vienas priskyrimas, jokių papildomų sakinių
    body = text.split("window.KS_BUILD = {", 1)[1]
    assert body.count("DEFAULT_DATA_URL") == 1
    assert re.fullmatch(r"\n  DEFAULT_DATA_URL: \"[\x20-\x7e]*\",\n};\n", body), body
    if NODE:
        value = baked(out)
        assert value.startswith("https://x.example/")
        assert value.endswith("/data/")


# ------------------------------------------------------------- --reset ir sintaksė
def test_reset_identical_to_repo(tmp_path):
    r, out = run(tmp_path, "--reset", env_url="https://ignored.example/data")
    assert r.returncode == 0, r.stderr
    assert out.read_bytes() == REPO_BUILD_CONFIG.read_bytes()


def test_empty_url_equals_reset(tmp_path):
    r, out = run(tmp_path, "--url", "")
    assert r.returncode == 0
    assert out.read_bytes() == REPO_BUILD_CONFIG.read_bytes()


def test_reset_after_set_restores(tmp_path):
    run(tmp_path, "--url", "https://a.example/data")
    r, out = run(tmp_path, "--reset")
    assert r.returncode == 0
    assert out.read_bytes() == REPO_BUILD_CONFIG.read_bytes()
    assert not (tmp_path / "build_config.js.tmp").exists()


@pytest.mark.skipif(not NODE, reason="node nerastas")
@pytest.mark.parametrize("args", [
    ("--reset",),
    ("--url", "https://vardas.github.io/kuro-sargas/data"),
    ("--url", "http://192.168.1.10"),
    ("--url", "https://x.example/</script><script>alert(1)</script>/data"),
])
def test_generated_passes_node_check(tmp_path, args):
    r, out = run(tmp_path, *args)
    assert r.returncode == 0, r.stderr
    chk = subprocess.run([NODE, "--check", str(out)], capture_output=True, text=True, timeout=30)
    assert chk.returncode == 0, chk.stderr


@pytest.mark.skipif(not NODE, reason="node nerastas")
def test_repo_build_config_passes_node_check():
    chk = subprocess.run([NODE, "--check", str(REPO_BUILD_CONFIG)], capture_output=True, text=True, timeout=30)
    assert chk.returncode == 0, chk.stderr


def test_baked_url_accepted_by_frontend_rules(tmp_path):
    """Įkeptas adresas turi atitikti ir config.js normalizeDataBase taisykles (https arba LAN http)."""
    if not NODE:
        pytest.skip("node nerastas")
    r, out = run(tmp_path, "--url", "http://192.168.1.10:8000/data/latest.json")
    assert r.returncode == 0
    js = f"""
const fs = require('fs');
const store = {{}};
global.window = {{ location: {{ protocol: 'file:', hostname: '', port: '', origin: 'null', href: 'file:///x' }} }};
global.localStorage = {{ getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => {{ store[k] = String(v); }}, removeItem: (k) => {{ delete store[k]; }} }};
eval(fs.readFileSync({str(out)!r}, 'utf8'));
eval(fs.readFileSync({str(ROOT / 'frontend/js/config.js')!r}, 'utf8'));
process.stdout.write(window.KS.config.buildDataUrl);
"""
    res = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "http://192.168.1.10:8000/data/"
