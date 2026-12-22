"""Rank readings agree on what a position is, which engine it is from, and whose visibility is compared with whose.

- SE Ranking stores "not ranking" as 0, empty or 101: only 1-100 is a rank.
- A project tracked on several engines stores every keyword once per engine: readings use the primary engine.
- The client's own visibility is read from the same competitor payload as its peers', so the comparison is like for like.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from app.core.settings import get_settings
from app.ingestion.seranking.publish import publish_seranking_search
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus
from app.models.seranking import (
    OWN_SITE_COMPETITOR_ID,
    FactSerCompetitor,
    FactSerKeyword,
    FactSerOwnVisibility,
    FactSerRanking,
    SerSiteEngine,
    StagingSerCompetitor,
)
from app.services.rank_engine import ranked

GOOGLE, BING = "1", "2"


def _engines(db, client):
    db.add(SerSiteEngine(client_id=client.id, site_engine_id=GOOGLE, name="Google USA", keyword_count=10))
    db.add(SerSiteEngine(client_id=client.id, site_engine_id=BING, name="Bing USA", keyword_count=10))


def test_only_one_to_a_hundred_is_a_rank():
    assert [ranked(v) for v in (None, 0, Decimal("0"), 1, Decimal("7.5"), 100, 101, Decimal("101"))] == [None, None, None, 1.0, 7.5, 100.0, None, None]


def test_keyword_movement_treats_101_as_not_ranking(db, client_a):
    from app.services.bi import keyword_movement

    _engines(db, client_a)
    first, last = date(2026, 10, 2), date(2026, 10, 30)
    for term, before, after in (("entered", 101, 40), ("dropped", 12, 101), ("held", 101, 101)):
        for day, pos in ((first, before), (last, after)):
            db.add(FactSerRanking(client_id=client_a.id, site_engine_id=GOOGLE, keyword_id=term, keyword=term, date=day, position=pos))
    # Bing has the opposite story; it must not leak in.
    db.add(FactSerRanking(client_id=client_a.id, site_engine_id=BING, keyword_id="entered", keyword="entered", date=last, position=3))
    db.commit()

    out = keyword_movement(db, client_a, first, last)
    rows = {k["keyword"]: k for k in out["keywords"]}
    assert (rows["entered"]["start"], rows["entered"]["end"], rows["entered"]["state"]) == (None, 40.0, "new")
    assert (rows["dropped"]["start"], rows["dropped"]["end"], rows["dropped"]["state"]) == (12.0, None, "lost")
    assert rows.get("held") is None or (rows["held"]["start"], rows["held"]["end"]) == (None, None)
    assert out["engine"]["name"] == "Google USA"


def test_search_visibility_tracker_positions_treat_101_as_not_ranking(db, client_a):
    from app.services.search_visibility import _ser

    _engines(db, client_a)
    first, last = date(2026, 10, 2), date(2026, 10, 30)
    for day, pos in ((first, 101), (last, 9)):
        db.add(FactSerRanking(client_id=client_a.id, site_engine_id=GOOGLE, keyword_id="k", keyword="roof repair", date=day, position=pos))
    db.add(FactSerRanking(client_id=client_a.id, site_engine_id=BING, keyword_id="k", keyword="roof repair", date=last, position=1))
    db.commit()

    row = _ser(db, client_a, ["roof repair"], first, last)["roof repair"]
    assert (row["start"], row["end"]) == (None, 9.0)


def _tracked(db, client, engine, term, current, previous, url="https://example.com/page"):
    db.add(FactSerKeyword(client_id=client.id, site_engine_id=engine, keyword_id=term, keyword=term, is_tracked=True,
                          current_position=current, previous_position=previous, ranking_url=url, checked_at=date(2026, 10, 30)))


def test_content_refresh_reads_one_engine_and_no_drop_from_101(db, client_a):
    from app.services.content_refresh import ranked_terms, watch_by_page

    _engines(db, client_a)
    _tracked(db, client_a, GOOGLE, "roof repair", 15, 101)  # entered the top 100: no drop to measure
    _tracked(db, client_a, GOOGLE, "gutter cleaning", 101, 8, url="https://example.com/gutters")  # not ranking now
    _tracked(db, client_a, BING, "roof repair", 4, 14)  # another engine's reading of the same term
    _tracked(db, client_a, BING, "siding", 12, 2, url="https://example.com/siding")
    db.commit()

    pages = watch_by_page(db, client_a)
    rows = [r for rs in pages.values() for r in rs]
    assert [(r["term"], r["position"], r["change"], r["slipping"]) for r in rows] == [("roof repair", 15.0, None, False)]

    terms = ranked_terms(db, client_a)
    assert {t for ts in terms.values() for t in ts} == {"roof repair"}


def test_keyword_map_lists_each_term_once_from_the_primary_engine(db, client_a):
    from app.services.decisions import keyword_page_map_view

    _engines(db, client_a)
    _tracked(db, client_a, GOOGLE, "roof repair", 6, 7)
    _tracked(db, client_a, BING, "roof repair", 40, 41)
    _tracked(db, client_a, BING, "bing only", 3, 3)
    db.commit()

    rows = keyword_page_map_view(db, client_a.id)
    rows = rows["keywords"]
    by = {}
    for r in rows:
        by.setdefault(r["keyword"], []).append(r)
    assert list(by) == ["roof repair"] and len(by["roof repair"]) == 1
    assert by["roof repair"][0]["current_position"] == 6.0


def test_automatic_map_counts_one_engine(db, client_a):
    from app.services.automatic_keyword_map import evaluate

    _engines(db, client_a)
    _tracked(db, client_a, GOOGLE, "roof repair", 6, 7)
    _tracked(db, client_a, BING, "roof repair", 40, 41)
    _tracked(db, client_a, BING, "bing only", 3, 3)
    db.commit()
    assert set(evaluate(db, client_a, today=date(2026, 10, 30))) == {"roof repair"}


def _job(db, client, end):
    integration = db.query(Integration).filter(Integration.client_id == client.id, Integration.provider == IntegrationProvider.SE_RANKING).one()
    integration.connection_status = ConnectionStatus.CONNECTED
    integration.external_property_id = "12345"
    job = SyncJob(id=uuid4(), client_id=client.id, source="se_ranking_search", start_date=end - timedelta(days=2), end_date=end, status=SyncJobStatus.QUEUED)
    db.add(job)
    db.commit()
    return job


def _fetch(db, job, metrics_by_engine):
    from app.ingestion.seranking.fetch import fetch_seranking_search

    with (
        patch("app.ingestion.seranking.fetch.ser_client.list_search_engines", return_value=[{"id": GOOGLE, "name": "Google USA"}, {"id": BING, "name": "Bing USA"}]),
        patch("app.ingestion.seranking.fetch._record_site_engines"),
        patch("app.ingestion.seranking.fetch.ser_client.list_keyword_groups", return_value=[]),
        patch("app.ingestion.seranking.fetch.ser_client.list_keywords", return_value=[]),
        patch("app.ingestion.seranking.fetch.ser_client.list_positions", return_value=[]),
        patch("app.ingestion.seranking.fetch.ser_client.list_competitors", return_value=[{"id": "101", "url": "https://www.webfx.com"}]),
        patch("app.ingestion.seranking.fetch.ser_client.competitor_metrics", side_effect=lambda **kw: metrics_by_engine.get(str(kw["site_engine_id"]))),
        patch("app.ingestion.seranking.fetch.ser_client.site_summary", return_value={}),
    ):
        fetch_seranking_search(db, job)


def test_sync_records_the_clients_own_visibility_from_the_competitor_payload(db, client_a, monkeypatch):
    monkeypatch.setenv("SE_RANKING_API_KEY", "test-key")
    get_settings.cache_clear()
    client_a.domain = "example.com"
    end = date(2026, 10, 30)
    job = _job(db, client_a, end)
    _fetch(db, job, {
        GOOGLE: [{"domain": "www.webfx.com", "visibility": 57.01}, {"domain": "www.example.com", "visibility": 12.4}],
        BING: [{"domain": "www.webfx.com", "visibility": 30}],  # in no Bing top 10: 0, as for a competitor
    })
    staged = db.query(StagingSerCompetitor).filter(StagingSerCompetitor.job_id == job.id, StagingSerCompetitor.competitor_id == OWN_SITE_COMPETITOR_ID).all()
    assert {(r.site_engine_id, r.visibility) for r in staged} == {(GOOGLE, Decimal("12.4")), (BING, Decimal("0"))}

    publish_seranking_search(db, job)
    db.commit()
    own = {(r.site_engine_id, r.metric_date): float(r.visibility) for r in db.query(FactSerOwnVisibility).filter_by(client_id=client_a.id)}
    assert own == {(GOOGLE, end): 12.4, (BING, end): 0.0}
    # The own site never shows up as one of its competitors.
    assert {r.competitor_id for r in db.query(FactSerCompetitor).filter_by(client_id=client_a.id)} == {"101"}
    get_settings.cache_clear()


def test_no_competitor_payload_records_no_own_score(db, client_a, monkeypatch):
    monkeypatch.setenv("SE_RANKING_API_KEY", "test-key")
    get_settings.cache_clear()
    client_a.domain = "example.com"
    job = _job(db, client_a, date(2026, 10, 30))
    _fetch(db, job, {})
    publish_seranking_search(db, job)
    db.commit()
    assert db.query(FactSerOwnVisibility).filter_by(client_id=client_a.id).count() == 0
    get_settings.cache_clear()


def test_triage_visibility_trend_uses_the_own_score_on_the_primary_engine(db, client_a):
    from app.services import own_visibility

    _engines(db, client_a)
    today = date(2026, 10, 30)
    db.add_all([
        FactSerOwnVisibility(client_id=client_a.id, site_engine_id=GOOGLE, metric_date=today - timedelta(days=91), visibility=20),
        FactSerOwnVisibility(client_id=client_a.id, site_engine_id=GOOGLE, metric_date=today - timedelta(days=1), visibility=15),
        FactSerOwnVisibility(client_id=client_a.id, site_engine_id=BING, metric_date=today, visibility=80),
    ])
    db.commit()
    assert own_visibility.latest(db, client_a.id, None, today) == 15.0
    assert own_visibility.nearest(db, client_a.id, today - timedelta(days=90), 7) == 20.0

    from app.services.triage_signals import visibility_signals

    signals = visibility_signals(db, client_a, today=today, ai_period=None)
    assert (signals.visibility_percent, signals.visibility_percent_90d_ago) == (15.0, 20.0)
