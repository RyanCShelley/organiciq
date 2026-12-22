"""Rank readings use one search engine per client, and say which.

A project tracked on Google desktop and Google mobile stores two rows per keyword and day. Grouped by keyword alone,
one engine's reading overwrote the other's and every keyword counted twice.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.models.seranking import FactSerRanking, SerSiteEngine
from app.services import rank_engine
from app.services.baseline_pillars import _watchlist_pillar
from app.services.decision_measurements import keyword_readings

DAY = date(2026, 11, 10)


def _rank(db, client, engine, keyword, position):
    db.add(FactSerRanking(client_id=client.id, date=DAY, site_engine_id=engine, keyword_id=keyword, keyword=keyword, position=Decimal(position)))


def _two_engines(db, client):
    db.add_all([
        SerSiteEngine(client_id=client.id, site_engine_id="7", search_engine_id="210", name="Google USA (mobile)", keyword_count=50),
        SerSiteEngine(client_id=client.id, site_engine_id="9", search_engine_id="200", name="Google USA", keyword_count=40),
    ])
    for kw, desktop, mobile in (("pool leak", "3", "8"), ("leak detection", "12", "20")):
        _rank(db, client, "9", kw, desktop)
        _rank(db, client, "7", kw, mobile)
    db.commit()


def test_the_primary_engine_is_google_desktop_and_the_screen_can_name_it(db, client_a):
    _two_engines(db, client_a)
    assert rank_engine.primary_engine(db, client_a.id) == "9"  # desktop, though mobile tracks more keywords
    assert rank_engine.describe(db, client_a.id) == {"site_engine_id": "9", "name": "Google USA", "other_engines": 1}


def test_keyword_readings_and_counts_use_one_engine(db, client_a):
    _two_engines(db, client_a)
    readings = keyword_readings(db, client_a.id, DAY)
    assert {k: r["position"] for k, r in readings.items()} == {"pool leak": 3.0, "leak detection": 12.0}
    assert {r["engine"] for r in readings.values()} == {"9"}
    pillar = _watchlist_pillar(db, client_a.id, DAY)
    assert pillar["ranked_keywords"] == 2 and pillar["avg_position"] == 7.5  # not 4 keywords averaging 10.75


def test_without_engine_names_the_engine_with_most_readings_is_used(db, client_a):
    for kw in ("a", "b", "c"):
        _rank(db, client_a, "4", kw, "5")
    _rank(db, client_a, "3", "a", "9")
    db.commit()
    assert rank_engine.primary_engine(db, client_a.id) == "4"
    assert rank_engine.describe(db, client_a.id)["name"] is None


def test_a_client_with_no_rankings_has_no_engine(db, client_a):
    assert rank_engine.primary_engine(db, client_a.id) is None and rank_engine.describe(db, client_a.id) is None
