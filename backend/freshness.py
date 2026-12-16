"""Kainų šviežumo logika (statusas + lietuviškas tekstas).

Slenksčiai (amžius = now - updated_at):
  * fresh  – < 24 val.
  * aging  – 24 val. ... 72 val. (imtinai)
  * stale  – > 72 val.

Visos funkcijos priima `now` parametrą (testams); numatyta – dabartinis UTC.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"
FRESH_MAX_MIN = 24 * 60          # < 24 val. -> fresh
AGING_MAX_MIN = 72 * 60          # <= 72 val. -> aging, > 72 val. -> stale


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, ISO_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(ISO_FMT)


def age_seconds(updated_at: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    dt = parse_iso(updated_at)
    if dt is None:
        return None
    now = now or utcnow()
    return max(0.0, (now - dt).total_seconds())


def age_minutes(updated_at: Optional[str], now: Optional[datetime] = None) -> Optional[int]:
    """Amžius pilnomis minutėmis (apvalinama žemyn, ne mažiau 0); None – nežinomas laikas."""
    sec = age_seconds(updated_at, now)
    return None if sec is None else int(sec // 60)


def freshness_status(age_sec: Optional[float]) -> str:
    """'fresh' | 'aging' | 'stale'. Nežinomas amžius laikomas 'stale'."""
    if age_sec is None:
        return "stale"
    if age_sec < FRESH_MAX_MIN * 60:
        return "fresh"
    if age_sec <= AGING_MAX_MIN * 60:
        return "aging"
    return "stale"


def freshness_text(age_min: Optional[int]) -> str:
    """Lietuviškas tekstas: „atnaujinta ką tik“, „atnaujinta prieš 35 min.“, ..."""
    if age_min is None:
        return "atnaujinimo laikas nežinomas"
    if age_min < 1:
        return "atnaujinta ką tik"
    if age_min < 60:
        return f"atnaujinta prieš {age_min} min."
    hours = age_min // 60
    if hours < 24:
        return f"atnaujinta prieš {hours} val."
    return f"atnaujinta prieš {hours // 24} d."


def describe(updated_at: Optional[str], now: Optional[datetime] = None) -> dict[str, Any]:
    """{'age_minutes', 'freshness', 'freshness_text'} pagal ISO laiką."""
    sec = age_seconds(updated_at, now)
    mins = None if sec is None else int(sec // 60)
    return {
        "age_minutes": mins,
        "freshness": freshness_status(sec),
        "freshness_text": freshness_text(mins),
    }


def valid_iso(value: Any) -> Optional[str]:
    """ISO laikas, jei jis tinkamo formato, kitaip None (naudojama ir kaip SQL funkcija)."""
    return value if parse_iso(value) is not None else None


def effective_updated(updated_at_source: Any, last_change_at: Any) -> Optional[str]:
    """Laikas, nuo kurio skaičiuojamas kainos šviežumas.

    1. šaltinio laikas (updated_at_source), jei tinkamas;
    2. kitaip – kada ši kaina pirmą kartą užfiksuota (paskutinis price_history
       įrašas šiai stočiai + kurui);
    3. kitaip None -> „atnaujinimo laikas nežinomas“, stale.
    checked_at NENAUDOJAMAS: jis atsinaujina kiekvieno sync metu ir rodytų „ką tik“.
    """
    return valid_iso(updated_at_source) or valid_iso(last_change_at)


def _finite_positive(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value > 0 else None


def _get(row: Mapping[str, Any], key: str) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def price_object(row: Mapping[str, Any], now: Optional[datetime] = None) -> Optional[dict[str, Any]]:
    """current_prices eilutė -> API kainos objektas arba None (sugadinta kaina).

    `row` gali turėti papildomą stulpelį `last_change_at` (MAX(price_history.recorded_at)).
    Ne skaičius / ne baigtinė / <= 0 kaina -> None; tokia prev_price -> null.
    """
    price = _finite_positive(_get(row, "price"))
    if price is None:
        return None
    prev = _finite_positive(_get(row, "prev_price"))
    updated = effective_updated(_get(row, "updated_at_source"), _get(row, "last_change_at"))
    obj = {
        "fuel": _get(row, "fuel"),
        "price": round(price, 3),
        "prev_price": None if prev is None else round(prev, 3),
        "price_diff": None if prev is None else round(price - prev, 3),
        "updated_at": updated,
        "checked_at": _get(row, "checked_at"),
        "source": _get(row, "source"),
    }
    obj.update(describe(updated, now))
    return obj
