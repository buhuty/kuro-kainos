#!/usr/bin/env python3
"""Įrašo numatytąjį HTTPS duomenų adresą į frontend/js/build_config.js.

Naudojama prieš `npx cap sync android` (APK veikia iškart, be ⚙ nustatymų)
ir Vercel build'e.

    KURO_DEFAULT_DATA_URL=https://vardas.github.io/kuro-sargas/data python3 scripts/set_default_url.py
    python3 scripts/set_default_url.py --url https://vardas.github.io/kuro-sargas/data
    python3 scripts/set_default_url.py --reset      # grąžina tuščią (repo numatytąjį)

Tik standartinė biblioteka. Adresas validuojamas: https (http – tik localhost /
privatūs IP), be kredencialų, be ?/#. Netinkamas → klaida (exit 2).
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "frontend" / "js" / "build_config.js"

TEMPLATE = """/* Kuro Sargas – surinkimo (build) konfigūracija.
 * Šį failą perrašo build skriptas (pvz. scripts/set_default_url.py), įrašydamas numatytąjį
 * HTTPS duomenų adresą (katalogą su latest.json / history.json), kad APK veiktų be nustatymų.
 * Tuščias = nenurodyta (bus bandoma ./data/ arba rodomi nustatymai). */
window.KS_BUILD = {{
  DEFAULT_DATA_URL: {url},
}};
"""


def _is_local_host(host: str) -> bool:
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def normalize(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if len(url) > 300:
        raise ValueError("adresas per ilgas")
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http"):
        raise ValueError("leidžiamas tik https:// (http – tik localhost/LAN)")
    if not parts.hostname:
        raise ValueError("nėra host'o")
    if parts.username or parts.password:
        raise ValueError("adrese negali būti prisijungimo duomenų")
    if parts.query or parts.fragment:
        raise ValueError("adrese negali būti ? ar #")
    if parts.scheme == "http" and not _is_local_host(parts.hostname):
        raise ValueError("viešam adresui privalomas https://")
    path = parts.path
    if path.endswith("latest.json"):
        path = path[: -len("latest.json")]
    path = path.rstrip("/") + "/"
    netloc = parts.netloc
    return f"{parts.scheme}://{netloc}{path}"


def render(url: str) -> str:
    # json.dumps eilutė yra ir galiojanti JS eilutė; papildomai pabėgame '<' (</script>).
    if not url:
        return TEMPLATE.format(url="''")
    return TEMPLATE.format(url=json.dumps(url, ensure_ascii=True).replace("<", "\\u003c"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", help="duomenų katalogo URL (numatyta – env KURO_DEFAULT_DATA_URL)")
    ap.add_argument("--reset", action="store_true", help="įrašyti tuščią adresą")
    ap.add_argument("--out", default=str(TARGET), help="build_config.js kelias")
    args = ap.parse_args(argv)

    raw = "" if args.reset else (args.url if args.url is not None else os.environ.get("KURO_DEFAULT_DATA_URL", ""))
    try:
        url = normalize(raw)
    except ValueError as e:
        print(f"set_default_url: netinkamas adresas: {e}", file=sys.stderr)
        return 2
    out = Path(args.out)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(render(url), encoding="utf-8")
    os.replace(tmp, out)
    print(f"set_default_url: DEFAULT_DATA_URL = {url or '(tuščias)'} → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
