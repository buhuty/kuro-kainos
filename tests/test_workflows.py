"""Statinė GitHub Actions workflow'ų ir vercel.json patikra (be tinklo)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"
DEPLOY = WF / "deploy-pages.yml"
APK = WF / "build-apk.yml"
VERCEL = ROOT / "vercel.json"
SHA_RX = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.\-/]+@[0-9a-f]{40}$")


def load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    # PyYAML (YAML 1.1) „on:“ raktą paverčia True
    if True in data and "on" not in data:
        data["on"] = data.pop(True)
    return data


def all_uses(wf: dict) -> list[str]:
    out = []
    for job in wf["jobs"].values():
        if "uses" in job:
            out.append(job["uses"])
        for st in job.get("steps", []):
            if "uses" in st:
                out.append(st["uses"])
    return out


@pytest.fixture(scope="module", params=[DEPLOY, APK], ids=["deploy-pages", "build-apk"])
def wf(request):
    return load(request.param)


def test_workflow_files_exist():
    assert DEPLOY.is_file() and APK.is_file()


def test_yaml_valid_structure(wf):
    assert isinstance(wf.get("name"), str) and wf["name"]
    assert "on" in wf and wf["on"]
    assert isinstance(wf.get("jobs"), dict) and wf["jobs"]
    for name, job in wf["jobs"].items():
        assert "runs-on" in job, name
        assert isinstance(job.get("timeout-minutes"), int), f"{name}: trūksta timeout-minutes"
        for st in job.get("steps", []):
            assert ("uses" in st) != ("run" in st), f"{name}: žingsnis turi turėti tik uses ARBA run: {st}"


def test_all_uses_pinned_to_sha(wf):
    uses = all_uses(wf)
    assert uses
    bad = [u for u in uses if not SHA_RX.match(u)]
    assert not bad, f"neprisegti prie 40 simbolių SHA: {bad}"


def test_uses_have_version_comment():
    for path in (DEPLOY, APK):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\s*(-\s*)?uses:", line):
                assert re.search(r"@[0-9a-f]{40}\s+#\s*v\d", line), f"{path.name}: {line.strip()}"


def test_top_level_permissions_read_only(wf):
    assert wf.get("permissions") == {"contents": "read"}


def test_no_write_all_or_pull_request_target(wf):
    assert "pull_request_target" not in wf["on"]
    for name, job in wf["jobs"].items():
        perms = job.get("permissions")
        assert perms != "write-all", name
        if isinstance(perms, dict):
            assert perms.get("contents", "read") != "write", f"{name}: contents: write nereikalingas"


def test_no_untrusted_expression_in_run(wf):
    """Nekeliama ${{ github.event.* }} / vars.* tiesiai į run: (komandų injekcija) – tik per env."""
    for name, job in wf["jobs"].items():
        for st in job.get("steps", []):
            run = st.get("run", "")
            assert not re.search(r"\$\{\{\s*(github\.event|vars\.|inputs\.|github\.head_ref)", run), f"{name}/{st.get('name')}"


# --------------------------------------------------------------- deploy-pages.yml
def test_deploy_triggers_and_cron():
    wf = load(DEPLOY)
    on = wf["on"]
    crons = [c["cron"] for c in on["schedule"]]
    assert crons[0] == "15 */2 * * *", crons
    # papildomi cron'ai (pvz. savaitinis keepalive) neturi paleisti build/deploy
    extra = crons[1:]
    build_if = str(wf["jobs"]["build"].get("if", ""))
    for c in extra:
        assert c in build_if and "!=" in build_if, f"papildomas cron {c!r} paleistų publikavimą: if={build_if!r}"
    assert "workflow_dispatch" in on
    assert "push" in on and "frontend/**" in on["push"]["paths"]
    assert set(on["push"]["branches"]) & {"master", "main"}


def test_deploy_jobs_permissions():
    jobs = load(DEPLOY)["jobs"]
    perms = jobs["build"].get("permissions", {"contents": "read"})
    assert perms.get("contents") == "read"
    assert all(v in ("read", "none") for v in perms.values()), f"build job be rašymo teisių: {perms}"
    assert jobs["deploy"]["permissions"] == {"pages": "write", "id-token": "write"}
    assert jobs["deploy"]["needs"] == "build"
    assert jobs["deploy"]["environment"]["name"] == "github-pages"
    assert any(u.startswith("actions/deploy-pages@") for u in all_uses({"jobs": {"d": jobs["deploy"]}}))
    if "keepalive" in jobs:
        assert jobs["keepalive"]["permissions"] == {"actions": "write"}
        assert "schedule" in jobs["keepalive"].get("if", ""), "keepalive tik pagal tvarkaraštį"
        assert not jobs["keepalive"].get("needs")


def test_deploy_concurrency_no_cancel():
    wf = load(DEPLOY)
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_exit_code_3_stops_before_upload():
    """export_static exit 3 -> build job baigiasi (exit 3) ANKSČIAU nei upload-pages-artifact."""
    steps = load(DEPLOY)["jobs"]["build"]["steps"]
    idx_export = next(i for i, s in enumerate(steps) if "export_static" in s.get("run", ""))
    idx_upload = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-pages-artifact@"))
    assert idx_export < idx_upload
    export = steps[idx_export]
    run = export["run"]
    # neturi būti continue-on-error / if: always() tarp eksporto ir upload
    for s in steps[idx_export:idx_upload + 1]:
        assert not s.get("continue-on-error"), s.get("name")
        assert "always()" not in str(s.get("if", "")) and "failure()" not in str(s.get("if", "")), s.get("name")
    assert "set +e" in run and "code=$?" in run and "set -e" in run
    assert re.search(r'if \[ "\$code" -eq 3 \]; then.*?exit 3', run, re.S)
    assert re.search(r'elif \[ "\$code" -ne 0 \]; then.*?exit "\$code"', run, re.S)
    assert "--seed-from" in run and "--sync" in run
    assert "--out site/data" in run


def test_exit_code_3_shell_semantics(tmp_path):
    """Paleidžiame realų eksporto žingsnio bash kodą su fiktyviu python, grąžinančiu 3 / 0."""
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash nerastas")
    steps = load(DEPLOY)["jobs"]["build"]["steps"]
    run = next(s for s in steps if "export_static" in s.get("run", ""))["run"]
    fake = tmp_path / "bin"
    fake.mkdir()
    for code, sync_ok in ((3, None), (1, None), (0, True), (0, False)):
        py = fake / "python"
        latest = json.dumps({"sync_ok": sync_ok})
        py.write_text("#!/bin/bash\n"
                      'if [ "$1" = "-m" ]; then mkdir -p site/data; '
                      f"echo '{latest}' > site/data/latest.json; exit {code}; fi\n"
                      f'exec {shutil.which("python3")} "$@"\n')
        py.chmod(0o755)
        work = tmp_path / f"w{code}{sync_ok}"
        (work / "frontend").mkdir(parents=True)
        (work / "frontend" / "index.html").write_text("<!DOCTYPE html>")
        r = subprocess.run([bash, "-e", "-o", "pipefail", "-c", run], cwd=work, capture_output=True, text=True,
                           env={"PATH": f"{fake}:/usr/bin:/bin", "SEED_URL": "https://x.example/data"}, timeout=30)
        if code == 3:
            assert r.returncode == 3 and "NEperrašomas" in r.stdout
        elif code == 1:
            assert r.returncode == 1
        else:
            assert r.returncode == 0, r.stdout + r.stderr
            assert ("::warning::" in r.stdout) == (sync_ok is False)


@pytest.mark.parametrize("var_url, pages_url, repo, expected", [
    ("", "", "Vardas/kuro-sargas", "https://vardas.github.io/kuro-sargas/data"),
    ("", "", "Vardas/vardas.github.io", "https://vardas.github.io/data"),
    ("", "https://vardas.github.io/kuro-sargas/", "Vardas/kuro-sargas", "https://vardas.github.io/kuro-sargas/data"),
    ("https://cdn.example/kuro/data/", "", "Vardas/kuro-sargas", "https://cdn.example/kuro/data"),
    ("http://cdn.example/data", "", "Vardas/kuro-sargas", None),
    ("https://cdn.example/data\ninjected=1", "", "Vardas/kuro-sargas", None),
    ("https://cdn.example/data?x=1", "", "Vardas/kuro-sargas", None),
    ("https://cdn.example/$(id)", "", "Vardas/kuro-sargas", None),
])
def test_deploy_url_step_https_only(tmp_path, var_url, pages_url, repo, expected):
    """Paleidžiamas tikras „Duomenų adresas“ žingsnis: tik https, jokios injekcijos į $GITHUB_OUTPUT."""
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash nerastas")
    steps = load(DEPLOY)["jobs"]["build"]["steps"]
    url_step = next(s for s in steps if s.get("id") == "url")
    assert url_step["env"]["VAR_URL"] == "${{ vars.KURO_DATA_URL }}"
    out = tmp_path / "gh_output"
    out.write_text("")
    env = {"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(out), "GITHUB_REPOSITORY": repo,
           "GITHUB_REPOSITORY_OWNER": repo.split("/")[0], "VAR_URL": var_url.replace("\\n", "\n"),
           "PAGES_URL": pages_url}
    r = subprocess.run([bash, "-e", "-c", url_step["run"]], env=env, capture_output=True, text=True, timeout=30)
    if expected is None:
        assert r.returncode != 0, r.stdout
        assert out.read_text() == ""
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        assert out.read_text() == f"data_url={expected}\n"


def test_deploy_site_assembly():
    steps = load(DEPLOY)["jobs"]["build"]["steps"]
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "cp -r frontend/. site/" in runs
    assert "test -f site/data/latest.json" in runs
    assert "test -f site/index.html" in runs
    i_cfg = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/configure-pages@"))
    i_up = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-pages-artifact@"))
    assert i_cfg < i_up
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-pages-artifact@"))
    assert upload["with"]["path"] == "site"


# --------------------------------------------------------------- build-apk.yml
def test_apk_bakes_data_url_via_env():
    wf = load(APK)
    steps = wf["jobs"]["build"]["steps"]
    bake = next(s for s in steps if "set_default_url.py" in s.get("run", ""))
    assert bake["env"]["VAR_URL"] == "${{ vars.KURO_DATA_URL }}"
    assert 'KURO_DEFAULT_DATA_URL="$url"' in bake["run"]
    names = [s.get("name", "") for s in steps]
    i_bake = steps.index(bake)
    i_sync = next(i for i, s in enumerate(steps) if "cap sync" in s.get("run", ""))
    assert i_bake < i_sync, f"URL turi būti įkeptas prieš cap sync: {names}"
    assert "scripts/set_default_url.py" in wf["on"]["push"]["paths"]


def test_apk_verify_and_upload():
    steps = load(APK)["jobs"]["build"]["steps"]
    verify = next(s for s in steps if "apksigner" in s.get("run", ""))
    assert "verify" in verify["run"]
    up = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert up["with"]["if-no-files-found"] == "error"


# --------------------------------------------------------------- vercel.json
def test_vercel_json():
    data = json.loads(VERCEL.read_text(encoding="utf-8"))
    assert data["outputDirectory"] == "frontend"
    assert data.get("framework") is None
    hdrs = {h["key"]: h["value"] for block in data.get("headers", []) for h in block["headers"]}
    assert hdrs.get("X-Content-Type-Options") == "nosniff"
    assert "X-Frame-Options" in hdrs or "frame-ancestors" in hdrs.get("Content-Security-Policy", "")
    assert "Strict-Transport-Security" in hdrs
    if "buildCommand" in data:
        assert "set_default_url.py" in data["buildCommand"]
