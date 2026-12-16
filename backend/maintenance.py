"""Periodinė duomenų bazės priežiūra (atminties / disko taupymas).

Šis modulis sąmoningai atskirtas nuo `backend/database.py` ir `backend/scrapers/`,
kurie niekada netrina duomenų. Čia leidžiama valyti TIK seną smulkią
`price_history` (> keep_days), visada paliekant bent 1 naujausią bazinį įrašą
prieš langą kiekvienai (station_id, fuel) porai.

`stations`, `current_prices` ir `daily_stats` NIEKADA netrinami (EV: tik `delete_stale_ev_stations`).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

DEFAULT_HISTORY_KEEP_DAYS = 90
_ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"


def prune_old_history(
    conn: sqlite3.Connection,
    keep_days: int = DEFAULT_HISTORY_KEEP_DAYS,
    now: Optional[datetime] = None,
    commit: bool = True,
) -> int:
    """Išvalo seną detalią `price_history` (> keep_days), palikdamas po 1 naujausią
    bazinį įrašą prieš langą kiekvienai (station_id, fuel) porai.
    """
    if not isinstance(keep_days, int) or isinstance(keep_days, bool):
        raise ValueError("keep_days turi būti sveikasis skaičius")
    if keep_days < 7:
        raise ValueError("keep_days turi būti >= 7")
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    cutoff = (now_dt - timedelta(days=keep_days)).strftime(_ISO_FMT)
    cur = conn.execute(
        """DELETE FROM price_history
            WHERE recorded_at < ?
              AND id NOT IN (
                  SELECT id FROM (
                      SELECT id,
                             ROW_NUMBER() OVER (
                                 PARTITION BY station_id, fuel
                                 ORDER BY recorded_at DESC, id DESC
                             ) AS rn
                        FROM price_history
                       WHERE recorded_at < ?
                  )
                  WHERE rn = 1
              )""",
        (cutoff, cutoff),
    )
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def delete_stale_ev_stations(conn: sqlite3.Connection, before_iso: str,
                             commit: bool = True) -> int:
    """Ištrina EV stoteles, nematytas paskutiniame PILNAME sėkmingame sync (`checked_at < before_iso`).

    Kviečiama tik iš `ev_vialietuva` po sėkmingo pilno sync (>= 70 % ankstesnio kiekio ir
    >= 500 stotelių). `ev_daily_stats` ir degalų lentelės neliečiamos.
    """
    if not isinstance(before_iso, str) or not before_iso:
        raise ValueError("before_iso privalomas")
    cur = conn.execute("DELETE FROM ev_stations WHERE checked_at < ?", (before_iso,))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)
