"""Bendri pytest nustatymai.

EV sinchronizacija (`run_all.sync_all` -> `ev_vialietuva.sync_ev`) numatytai išjungta,
kad esami testai nelįstų į tinklą (ev.vialietuva.lt). EV testuose ją įjungia
atskiri testai (tests/test_ev.py) per monkeypatch.
"""
import pytest


@pytest.fixture(autouse=True)
def _ev_sync_disabled(monkeypatch):
    monkeypatch.setenv("KURO_EV_SYNC", "0")
