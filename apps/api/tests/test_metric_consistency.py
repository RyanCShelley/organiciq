"""Metrics that have one meaning across the app: positions are impression-weighted, a rank of 101 is not a rank,
Bing duplicates keep a fair position, and Ads share of eligible searches only counts rows Google gave a share for."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.models.gsc import FactGscQueryPage
from app.models.seranking import FactSerRanking
from app.services.ads_report import _totals
from app.services.baseline_pillars import _watchlist_pillar
from app.services.bing_sync import merge_query_rows
from app.services.query_pages import pages_for_queries

DAY = date(2026, 11, 10)


def _query_row(db, client, day, impressions, position):
    db.add(FactGscQueryPage(
        id=uuid4(), client_id=client.id, date=day, query="organic seo", raw_url="/services", normalized_url="/services",
        country="", device="", impressions=Decimal(impressions), clicks=Decimal(0), ctr=Decimal(0),
        average_position=Decimal(position),
    ))


def test_the_page_shown_for_a_query_has_an_impression_weighted_position(db, client_a):
    _query_row(db, client_a, DAY, 3000, 4)
    _query_row(db, client_a, date(2026, 11, 11), 3, 40)
    db.commit()
    found = pages_for_queries(db, client_a.id, period=(DAY, date(2026, 11, 11)))["organic seo"]
    # A plain average would say 22; 3 impressions at 40 should barely move 3,000 at 4.
    assert round(found.average_position, 2) == round((3000 * 4 + 3 * 40) / 3003, 2)


def test_a_rank_of_101_is_not_counted_as_ranked(db, client_a):
    for kw, pos in (("a", "3"), ("b", "101"), ("c", "0")):
        db.add(FactSerRanking(client_id=client_a.id, date=DAY, site_engine_id="1", keyword_id=kw, keyword=kw, position=Decimal(pos)))
    db.commit()
    pillar = _watchlist_pillar(db, client_a.id, DAY)
    assert pillar["ranked_keywords"] == 1 and pillar["avg_position"] == 3


def test_bing_duplicates_in_a_week_merge_positions_by_weight():
    week = date(2026, 11, 2)
    rows = [
        {"week_start": week, "query": "Organic SEO", "impressions": 100, "clicks": 1, "avg_impression_position": 2.0, "avg_click_position": 1.0},
        {"week_start": week, "query": "organic seo", "impressions": 300, "clicks": 3, "avg_impression_position": 6.0, "avg_click_position": 5.0},
        {"week_start": week, "query": "ORGANIC SEO", "impressions": 0, "clicks": 0, "avg_impression_position": None, "avg_click_position": None},
    ]
    merged = merge_query_rows(rows)[(week, "organic seo")]
    assert merged["impressions"] == 400 and merged["clicks"] == 4
    assert merged["avg_impression_position"] == 5.0  # (100*2 + 300*6) / 400
    assert merged["avg_click_position"] == 4.0  # (1*1 + 3*5) / 4


def test_ads_share_ignores_rows_google_gave_no_share_for():
    search = SimpleNamespace(impressions=400, clicks=20, cost=10, conversions=1, eligible_impressions=1000)
    local_services = SimpleNamespace(impressions=900, clicks=30, cost=50, conversions=2, eligible_impressions=0)
    t = _totals([search, local_services])
    assert t["share"] == 40.0  # 400 of 1,000 eligible, not 1,300 of 1,000
    assert t["impressions"] == 1300  # totals still include every row
