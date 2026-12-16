"""Bendra kainų skaitymo logika (naudoja FastAPI `main.py` ir `export_static.py`).

Šviežumo laikas („updated_at“) visur skaičiuojamas vienodai
(žr. `freshness.effective_updated`): šaltinio laikas, kitaip paskutinis
price_history įrašas šiai stočiai + kurui (kada ši kaina atsirado), kitaip None.
`checked_at` šviežumui NENAUDOJAMAS.
"""
from __future__ import annotations

import sqlite3
from typing import Iterable, Iterator, Optional

from backend import freshness

# Kada dabartinė kaina užfiksuota: paskutinis istorijos įrašas šiai stočiai+kurui
# (indeksas idx_history_station_fuel_time).
LAST_CHANGE_SQL = ("SELECT MAX(ph.recorded_at) FROM price_history ph "
                   "WHERE ph.station_id = cp.station_id AND ph.fuel = cp.fuel")
# SQL išraiška (reikia register_sql_functions): efektyvus atnaujinimo laikas.
EFFECTIVE_UPDATED_SQL = (f"COALESCE(kuro_iso(cp.updated_at_source), "
                         f"kuro_iso(({LAST_CHANGE_SQL})))")


def register_sql_functions(conn: sqlite3.Connection) -> None:
    """Užregistruoja `kuro_iso()` (tinkamas ISO laikas arba NULL)."""
    conn.create_function("kuro_iso", 1, freshness.valid_iso, deterministic=True)


def current_price_rows(conn: sqlite3.Connection,
                       ids: Optional[Iterable[int]] = None) -> Iterator[sqlite3.Row]:
    """current_prices eilutės + stulpelis `last_change_at`.

    ids=None – visos kainos; kitaip – tik nurodytų stočių (dalimis po 500).
    """
    select = f"SELECT cp.*, ({LAST_CHANGE_SQL}) AS last_change_at FROM current_prices cp"
    if ids is None:
        yield from conn.execute(select + " ORDER BY cp.station_id, cp.fuel")
        return
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        yield from conn.execute(f"{select} WHERE cp.station_id IN ({marks})", chunk)
