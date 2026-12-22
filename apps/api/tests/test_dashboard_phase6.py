from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from app.models.config import ConversionDefinition, OrganicChannel
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.gsc import FactGscDaily, FactGscPage
from app.models.job import DataWatermark, ValidationStatus
from app.models.seranking import (
    FactSerCompetitor,
    FactSerKeyword,
    FactSerOwnVisibility,
    FactSerSiteSummary,
    SerSiteEngine,
)
from app.services.dashboard import (
    build_dashboard,
    period_lead_goal,
    previous_period,
    _ai_tracker_metrics,
    _search_sov,
)
from tests.conftest import client_header, date_window


def _watermark(db, client_id, source: str, fact_through: date) -> None:
    db.add(
        DataWatermark(
            id=uuid4(),
            client_id=client_id,
            source=source,
            fact_through_date=fact_through,
            validation_status=ValidationStatus.PASSED,
        )
    )


def test_dashboard_baseline_scales_selected_window_to_monthly(db, client_a):
    """Baseline cards follow the date filter and scale period totals to a monthly run-rate."""
    end = date(2026, 9, 9)
    start = end - timedelta(days=89)  # 90-day dashboard picker
    _watermark(db, client_a.id, "ga4", end)

    client_a.baseline_as_of = date(2026, 8, 11)
    client_a.baseline_monthly_sessions = 2865
    client_a.baseline_monthly_leads = 29
    client_a.baseline_lead_rate_pct = Decimal("1.01")
    client_a.baseline_source = "manual"
    client_a.baseline_notes = "GA4 window"

    db.add(
        ConversionDefinition(
            id=uuid4(),
            client_id=client_a.id,
            event_name="generate_lead",
            conversion_name="Lead",
            conversion_type="lead",
            is_primary=True,
            active=True,
        )
    )
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=end - timedelta(days=60),
            raw_url="https://example.com/old",
            normalized_url="https://example.com/old",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            sessions=Decimal("9000"),
            active_users=Decimal("9000"),
            views=Decimal("9000"),
        )
    )
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=end - timedelta(days=60),
            raw_url="https://example.com/old",
            normalized_url="https://example.com/old",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=90,
        )
    )
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=end - timedelta(days=5),
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            sessions=Decimal("2876"),
            active_users=Decimal("2000"),
            views=Decimal("3000"),
        )
    )
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=end - timedelta(days=5),
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=19,
        )
    )
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    baseline = payload["baseline"]
    assert baseline["configured"] is True
    assert baseline["current_window"]["from"] == start.isoformat()
    assert baseline["current_window"]["to"] == end.isoformat()
    assert baseline["current_window"]["days"] == 90
    # (9000 + 2876) * 30/90
    assert round(baseline["vs_current"]["sessions"]["current"], 4) == 3958.6667
    # (90 + 19) * 30/90
    assert round(baseline["vs_current"]["leads"]["current"], 4) == 36.3333
    assert len(baseline["vs_current"]["sessions"]["series"]) == 90
    assert payload["conversions"]["leads"]["current"] == 109
    assert len(payload["conversions"]["leads"]["series"]) == 90


def test_period_lead_goal_scales_to_dashboard_window():
    start = date(2026, 6, 4)
    end = date(2026, 9, 1)
    goal, days = period_lead_goal(25, start, end)
    assert days == 90
    assert goal == 75

    monthly_goal, monthly_days = period_lead_goal(25, date(2026, 8, 1), date(2026, 8, 30))
    assert monthly_days == 30
    assert monthly_goal == 25


def test_dashboard_lead_goal_progress_uses_period_target(db, client_a):
    start = date(2026, 6, 4)
    end = date(2026, 9, 1)
    client_a.monthly_lead_goal = 25
    _watermark(db, client_a.id, "ga4", end)
    db.add(
        ConversionDefinition(
            id=uuid4(),
            client_id=client_a.id,
            event_name="generate_lead",
            conversion_name="Lead",
            conversion_type="lead",
            is_primary=True,
            active=True,
        )
    )
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=30,
        )
    )
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    assert payload["conversions"]["monthly_lead_goal"] == 25
    assert payload["conversions"]["period_lead_goal"] == 75
    assert payload["conversions"]["goal_period_days"] == 90
    assert payload["conversions"]["goal_progress_pct"] == 40.0


def test_dashboard_aggregates_validated_facts(db, client, client_a, admin_user):
    start, end = date_window(7)
    prev_start, prev_end = previous_period(start, end)

    _watermark(db, client_a.id, "ga4", end)
    _watermark(db, client_a.id, "gsc_pages", end)
    _watermark(db, client_a.id, "se_ranking_search", end)

    db.add(
        ConversionDefinition(
            id=uuid4(),
            client_id=client_a.id,
            event_name="generate_lead",
            conversion_name="Lead",
            conversion_type="lead",
            is_primary=True,
            active=True,
        )
    )

    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=3,
        )
    )
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=prev_end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=1,
        )
    )
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            sessions=Decimal("100"),
            active_users=Decimal("80"),
            views=Decimal("150"),
            lead_sessions=Decimal("3"),
        )
    )
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=prev_end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            sessions=Decimal("50"),
            active_users=Decimal("40"),
            views=Decimal("60"),
            lead_sessions=Decimal("1"),
        )
    )
    db.add(
        FactGscDaily(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            impressions=Decimal("1000"),
            clicks=Decimal("40"),
            ctr=Decimal("0.04"),
            average_position=Decimal("5"),
        )
    )
    db.add(
        FactGscDaily(
            id=uuid4(),
            client_id=client_a.id,
            date=prev_end,
            impressions=Decimal("500"),
            clicks=Decimal("10"),
            ctr=Decimal("0.02"),
            average_position=Decimal("8"),
        )
    )
    db.add(
        FactGscPage(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/page",
            normalized_url="https://example.com/page",
            country="",
            device="",
            impressions=Decimal("1000"),
            clicks=Decimal("40"),
            ctr=Decimal("0.04"),
            average_position=Decimal("5"),
        )
    )
    db.add(
        FactGscPage(
            id=uuid4(),
            client_id=client_a.id,
            date=prev_end,
            raw_url="https://example.com/page",
            normalized_url="https://example.com/page",
            country="",
            device="",
            impressions=Decimal("500"),
            clicks=Decimal("10"),
            ctr=Decimal("0.02"),
            average_position=Decimal("8"),
        )
    )
    db.add(
        FactSerKeyword(
            id=uuid4(),
            client_id=client_a.id,
            site_engine_id="1",
            keyword_id="kw1",
            keyword="brand term",
            current_position=Decimal("4"),
            visibility=Decimal("12.5"),
            checked_at=end,
        )
    )
    # Four answers to two prompts: one names the brand, one also links the site.
    _llm_run(db, client_a.id, end, [("openai", "p1", "Cited + Mentioned", True, False), ("gemini", "p1", "Not visible", False, False), ("openai", "p2", "Not visible", False, False), ("gemini", "p2", "Not visible", False, False)])
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    assert payload["conversions"]["configured"] is True
    assert payload["conversions"]["leads"]["current"] == 3
    assert payload["conversions"]["leads"]["previous"] == 1
    assert payload["conversions"]["lead_rate"]["current"] == 3.0
    assert payload["traffic"]["gsc_clicks"]["current"] == 40.0
    assert payload["traffic"]["ga4_sessions"]["current"] == 100.0
    assert payload["visibility"]["search"]["gsc_impressions"]["current"] == 1000.0
    assert payload["visibility"]["ai"]["mention_presence"]["current"] == 25.0
    assert payload["visibility"]["ai"]["link_presence"]["current"] == 25.0
    assert payload["visibility"]["ai"]["tracked_prompt_source"] == "llm_tracker"
    assert payload["visibility"]["ai"]["prompt_count"] == 2


def test_dashboard_respects_watermark_cutoff(db, client, client_a, admin_user):
    start, end = date_window(7)
    cutoff = end - timedelta(days=2)
    _watermark(db, client_a.id, "ga4", cutoff)

    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="direct",
            session_medium="(none)",
            channel=OrganicChannel.DIRECT_UNATTRIBUTED,
            sessions=Decimal("999"),
            active_users=Decimal("999"),
            views=Decimal("999"),
        )
    )
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    assert payload["traffic"]["ga4_sessions"]["current"] == 0.0


def test_site_visibility_is_the_own_score_from_the_competitor_payload(db, client_a):
    """The headline is the client's own score, scored like its competitors'; the project summary is a different number."""
    end = date.today()
    start = end - timedelta(days=1)
    _watermark(db, client_a.id, "se_ranking_search", end)
    db.add(FactSerSiteSummary(id=uuid4(), client_id=client_a.id, metric_date=end, visibility=Decimal("19"), visibility_percent=Decimal("0.08")))
    db.add_all([
        FactSerOwnVisibility(client_id=client_a.id, site_engine_id="1315387", metric_date=end - timedelta(days=1), visibility=Decimal("11.5")),
        FactSerOwnVisibility(client_id=client_a.id, site_engine_id="1315387", metric_date=end, visibility=Decimal("12.5")),
    ])
    db.commit()

    search = build_dashboard(db, client_a, start, end)["visibility"]["search"]
    assert search["search_visibility"]["current"] == 12.5
    assert search["search_visibility_source"] == "se_ranking_competitor_metrics"
    # The sparkline is the same reading day by day, not the project summary.
    assert search["search_visibility"]["series"] == [11.5, 12.5]


def test_three_average_positions_are_kept_apart(db, client_a):
    """Search Console (impression-weighted), the rank tracker (named engine) and Bing each get their own figure and
    sparkline; none stands in for another."""
    from app.models.bing_stats import FactBingQueryStat
    from app.models.seranking import FactSerRanking

    end = date.today() - timedelta(days=3)
    start = end - timedelta(days=1)
    for source in ("se_ranking_search", "gsc_pages"):
        _watermark(db, client_a.id, source, end)
    db.add(SerSiteEngine(client_id=client_a.id, site_engine_id="1", name="Google USA", keyword_count=2))
    for term, positions in {"alpha": (4, 2), "beta": (101, 101)}.items():
        db.add(FactSerKeyword(client_id=client_a.id, site_engine_id="1", keyword_id=term, keyword=term, is_tracked=True))
        for day, pos in zip((start, end), positions):
            db.add(FactSerRanking(client_id=client_a.id, site_engine_id="1", keyword_id=term, keyword=term, date=day, position=pos))
    # Google: 100 impressions at 2 one day, 900 at 12 the next -> 11 weighted (a plain mean of the days would be 7).
    db.add(FactGscDaily(client_id=client_a.id, date=start, impressions=100, clicks=1, ctr=0, average_position=Decimal("2")))
    db.add(FactGscDaily(client_id=client_a.id, date=end, impressions=900, clicks=1, ctr=0, average_position=Decimal("12")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=start, query="a", query_key="a", impressions=30, clicks=0, avg_impression_position=Decimal("3")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=start, query="b", query_key="b", impressions=10, clicks=0, avg_impression_position=Decimal("7")))
    db.commit()

    search = build_dashboard(db, client_a, start, end)["visibility"]["search"]
    assert "average_position" not in search
    assert search["gsc_average_position"]["current"] == 11.0
    assert search["gsc_average_position"]["series"] == [2.0, 12.0]
    # 101 is "not ranking": only alpha counts, at 2 on the newest day; the sparkline is the same mean day by day.
    assert search["tracked_average_position"]["current"] == 2.0
    assert search["tracked_average_position"]["series"] == [4.0, 2.0]
    assert search["tracked_position_engine"]["name"] == "Google USA"
    assert search["bing_average_position"]["current"] == 4.0
    assert search["bing_average_position"]["series"] == [4.0, 4.0]


def test_site_visibility_is_unknown_until_the_own_score_is_recorded(db, client_a):
    end = date.today()
    _watermark(db, client_a.id, "se_ranking_search", end)
    db.add(FactSerSiteSummary(id=uuid4(), client_id=client_a.id, metric_date=end, visibility_percent=Decimal("0.08")))
    db.commit()

    search = build_dashboard(db, client_a, end, end)["visibility"]["search"]
    assert search["search_visibility"]["current"] is None
    assert search["search_visibility"]["series"] == []
    assert search["search_visibility_source"] is None
    assert search["search_sov"]["current"] is None


def test_search_sov_compares_like_for_like(db, client_a):
    """Own score and competitors' from one payload and engine: 10 against 16.26 + 57.01 + 46.85 + 0 + 0.59."""
    end = date.today()
    start = end
    period = (start, end)
    _watermark(db, client_a.id, "se_ranking_search", end)

    # The project summary (0-1 here) must not stand in for the own score: it would make the share 0.07%.
    db.add(FactSerSiteSummary(id=uuid4(), client_id=client_a.id, metric_date=end, visibility_percent=Decimal("0.08")))
    db.add(FactSerOwnVisibility(client_id=client_a.id, site_engine_id="1315387", metric_date=end, visibility=Decimal("10")))
    # Another engine's own score is ignored: one engine per client.
    db.add(FactSerOwnVisibility(client_id=client_a.id, site_engine_id="999", metric_date=end, visibility=Decimal("90")))
    db.add(SerSiteEngine(client_id=client_a.id, site_engine_id="1315387", name="Google USA", keyword_count=50))
    db.add(SerSiteEngine(client_id=client_a.id, site_engine_id="999", name="Bing USA", keyword_count=50))
    for competitor_id, visibility in [("c1", "16.26"), ("c2", "57.01"), ("c3", "46.85"), ("c4", "0"), ("c5", "0.59")]:
        db.add(
            FactSerCompetitor(
                id=uuid4(),
                client_id=client_a.id,
                site_engine_id="1315387",
                competitor_id=competitor_id,
                name=competitor_id,
                url=f"https://{competitor_id}.example/",
                visibility=Decimal(visibility),
                metric_date=end,
            )
        )
    db.commit()

    sov = _search_sov(db, client_a.id, period)
    assert round(sov, 2) == round(10 / (10 + 16.26 + 57.01 + 46.85 + 0.59) * 100, 2)

    search = build_dashboard(db, client_a, start, end)["visibility"]["search"]
    assert search["search_sov"]["current"] == sov
    assert search["search_sov"]["series"] == []
    assert search["search_sov_source"] == "competitor_visibility"
    assert search["search_visibility_engine"]["name"] == "Google USA"


def test_ai_presence_comes_from_the_llm_trackers_newest_run(db, client_a, client_b):
    end = date.today()
    _llm_run(db, client_a.id, end - timedelta(days=3), [("openai", "p1", "Not visible", False, False)])
    _llm_run(db, client_a.id, end, [("openai", "p1", "Mentioned", False, False), ("gemini", "p1", "Cited + Mentioned", True, False), ("openai", "p2", "Not visible", False, False), ("gemini", "p2", "Not visible", False, True)])
    _llm_run(db, client_b.id, end, [("openai", "p1", "Mentioned", True, False)])
    db.commit()

    metrics = _ai_tracker_metrics(db, client_a.id, (end - timedelta(days=6), end))
    # The answer to the prompt that names the brand is left out: 2 of the other 3 answers name the brand, 1 links the site.
    assert metrics["mention_presence"] == 66.7
    assert metrics["link_presence"] == 33.3
    assert metrics["prompt_count"] == 2
    assert metrics["mention_top3"] is None  # the tracker does not measure a top-three share
    assert _ai_tracker_metrics(db, client_a.id, None)["mention_presence"] is None

    payload = build_dashboard(db, client_a, end, end)
    assert payload["visibility"]["ai"]["mention_presence"]["current"] == 66.7
    assert payload["visibility"]["ai"]["tracked_prompt_source"] == "llm_tracker"


def test_traffic_by_channel_includes_conversions_and_bounce(db, client_a):
    end = date.today()
    start = end - timedelta(days=2)
    _watermark(db, client_a.id, "ga4", end)
    db.add(
        ConversionDefinition(
            id=uuid4(),
            client_id=client_a.id,
            event_name="generate_lead",
            conversion_name="Lead",
            conversion_type="lead",
            is_primary=True,
            active=True,
        )
    )
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            sessions=Decimal("100"),
            active_users=Decimal("80"),
            views=Decimal("150"),
            engaged_sessions=Decimal("60"),
        )
    )
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_a.id,
            date=end,
            raw_url="https://example.com/",
            normalized_url="https://example.com/",
            session_source="google",
            session_medium="organic",
            channel=OrganicChannel.ORGANIC_SEARCH,
            event_name="generate_lead",
            event_count=4,
        )
    )
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    rows = payload["traffic"]["by_channel"]
    assert len(rows) == 1
    assert rows[0]["channel"] == OrganicChannel.ORGANIC_SEARCH.value
    assert rows[0]["sessions"] == 100.0
    assert rows[0]["conversions"] == 4
    assert rows[0]["bounce_rate"] == 40.0


# --- D3 / D4: leads-focused channels and top pages --------------------------


def _ga4_page(db, client_id, *, url, day, sessions, views, channel=OrganicChannel.ORGANIC_SEARCH, lead_sessions=0):
    db.add(
        FactGa4Traffic(
            id=uuid4(),
            client_id=client_id,
            date=day,
            raw_url=url,
            normalized_url=url,
            session_source="google",
            session_medium="organic",
            channel=channel,
            sessions=Decimal(str(sessions)),
            active_users=Decimal(str(sessions)),
            views=Decimal(str(views)),
            lead_sessions=Decimal(str(lead_sessions)),
        )
    )


def _ga4_lead(db, client_id, *, url, day, count, channel=OrganicChannel.ORGANIC_SEARCH):
    db.add(
        FactGa4Event(
            id=uuid4(),
            client_id=client_id,
            date=day,
            raw_url=url,
            normalized_url=url,
            session_source="google",
            session_medium="organic",
            channel=channel,
            event_name="generate_lead",
            event_count=count,
        )
    )


def test_top_pages_keeps_high_traffic_non_converters(db, client_a):
    """
    Conversions rank a page higher, but a high-traffic page with no key events
    must still appear — those are usually the actionable rows.
    """
    from app.services.dashboard import _top_pages

    day = date(2026, 8, 15)
    period = (date(2026, 8, 1), date(2026, 8, 31))

    _ga4_page(db, client_a.id, url="https://example.com/converts", day=day, sessions=100, views=120)
    _ga4_lead(db, client_a.id, url="https://example.com/converts", day=day, count=10)
    # Far more traffic, zero conversions.
    _ga4_page(db, client_a.id, url="https://example.com/busy", day=day, sessions=5000, views=6000)
    db.commit()

    pages = _top_pages(db, client_a.id, None, period, lead_events=["generate_lead"])
    by_url = {p["page"]: p for p in pages}

    assert "https://example.com/busy" in by_url, "zero-conversion traffic page was dropped"
    assert "https://example.com/converts" in by_url
    assert by_url["https://example.com/converts"]["ga4_key_events"] == 10
    assert by_url["https://example.com/converts"]["lead_events_per_100_sessions"] == 10.0
    assert by_url["https://example.com/busy"]["lead_events_per_100_sessions"] == 0.0


def test_top_pages_ranks_converter_above_equal_traffic_page(db, client_a):
    from app.services.dashboard import _top_pages

    day = date(2026, 8, 15)
    period = (date(2026, 8, 1), date(2026, 8, 31))

    _ga4_page(db, client_a.id, url="https://example.com/a", day=day, sessions=500, views=600)
    _ga4_lead(db, client_a.id, url="https://example.com/a", day=day, count=5)
    _ga4_page(db, client_a.id, url="https://example.com/b", day=day, sessions=500, views=600)
    db.commit()

    pages = _top_pages(db, client_a.id, None, period, lead_events=["generate_lead"])

    assert pages[0]["page"] == "https://example.com/a"


def test_top_pages_works_without_search_console(db, client_a):
    """GSC used to be required — no rows meant an empty table."""
    from app.services.dashboard import _top_pages

    day = date(2026, 8, 15)
    _ga4_page(db, client_a.id, url="https://example.com/only-ga4", day=day, sessions=42, views=50)
    db.commit()

    pages = _top_pages(db, client_a.id, None, (date(2026, 8, 1), date(2026, 8, 31)))

    assert [p["page"] for p in pages] == ["https://example.com/only-ga4"]
    assert pages[0]["ga4_sessions"] == 42.0


def test_leads_by_channel_reports_rate_and_goal_share(db, client_a):
    from app.services.dashboard import _leads_by_channel

    day = date(2026, 8, 15)
    period = (date(2026, 8, 1), date(2026, 8, 31))

    # 25 leads from 25 visits: the rate is visits with a lead ÷ visits.
    _ga4_page(db, client_a.id, url="https://example.com/", day=day, sessions=1000, views=1200, lead_sessions=25)
    _ga4_lead(db, client_a.id, url="https://example.com/", day=day, count=25)
    db.commit()

    rows = _leads_by_channel(
        db, client_a.id, ["generate_lead"], period, period_goal=50
    )
    organic = next(r for r in rows if r["channel"] == OrganicChannel.ORGANIC_SEARCH.value)

    assert organic["leads"] == 25
    assert organic["sessions"] == 1000.0
    assert organic["lead_rate"] == 2.5
    assert organic["goal_contribution_pct"] == 50.0


def test_leads_by_channel_handles_missing_goal(db, client_a):
    from app.services.dashboard import _leads_by_channel

    day = date(2026, 8, 15)
    _ga4_page(db, client_a.id, url="https://example.com/", day=day, sessions=100, views=120)
    _ga4_lead(db, client_a.id, url="https://example.com/", day=day, count=3)
    db.commit()

    rows = _leads_by_channel(
        db, client_a.id, ["generate_lead"], (date(2026, 8, 1), date(2026, 8, 31)), period_goal=None
    )

    assert rows[0]["goal_contribution_pct"] is None


def test_gsc_domain_history_keeps_overlapping_dates_separate(db, client_a, client_b):
    from app.services.dashboard import _gsc_source_breakdown

    day = date(2026, 9, 1)
    for client, site, clicks, impressions in [
        (client_a, "sc-domain:example.com", 36, 31281),
        (client_a, "sc-domain:example.net", 95, 171077),
        (client_b, "sc-domain:unrelated.com", 999, 999),
    ]:
        db.add(FactGscDaily(client_id=client.id, date=day, gsc_site_url=site,
                            clicks=clicks, impressions=impressions, average_position=10))
    db.flush()
    result = _gsc_source_breakdown(db, client_a.id, (day, day))
    assert result["combined_history"] is True
    assert {item["property"]: item["clicks"] for item in result["properties"]} == {
        "sc-domain:example.com": 36, "sc-domain:example.net": 95,
    }
    assert sum(item["clicks"] for item in result["properties"]) == 131
    assert sum(item["impressions"] for item in result["properties"]) == 202358


def test_ai_chart_does_not_invent_observations(db, client_a):
    from app.services.dashboard import _daily_ai_presence_series

    day = date(2026, 9, 1)
    _llm_run(db, client_a.id, day, [("openai", "p1", "Not visible", False, False)])
    assert _daily_ai_presence_series(db, client_a.id, (day, day))["mention_presence"] == [0]
    assert _daily_ai_presence_series(db, client_a.id, (day, day + timedelta(days=1)))["mention_presence"] == []


def test_historical_dashboard_uses_dated_readings_for_current_cohort(db, client_a):
    from app.models.seranking import FactSerRanking
    from app.services.dashboard import _keyword_distribution, _tracked_keyword_position
    september = date(2026, 9, 30)
    for term, active, old, current in [("current", True, 8, 2), ("retired", False, 1, 1)]:
        db.add(FactSerKeyword(client_id=client_a.id, site_engine_id="engine", keyword_id=term,
            keyword=term, is_tracked=active, checked_at=date(2026, 10, 18), current_position=current))
        db.add(FactSerRanking(client_id=client_a.id, site_engine_id="engine", keyword_id=term,
            keyword=term, date=september, position=old))
    db.flush()
    period = (date(2026, 9, 1), september)
    assert _tracked_keyword_position(db, client_a.id, period) == 8
    assert _keyword_distribution(db, client_a.id, period) == {
        "top_3": 0, "top_10": 1, "top_20": 0, "beyond_20": 0, "not_ranking": 0}


def test_page_comparison_reads_the_entire_previous_cohort(db, client_a):
    from app.services.dashboard import _top_pages
    current = (date(2026, 9, 1), date(2026, 9, 30))
    previous = (date(2026, 8, 2), date(2026, 8, 31))
    target = "https://example.com/rising"
    _ga4_page(db, client_a.id, url=target, day=current[0], sessions=100, views=150)
    _ga4_lead(db, client_a.id, url=target, day=current[0], count=5)
    _ga4_page(db, client_a.id, url=target, day=previous[0], sessions=2, views=3)
    _ga4_lead(db, client_a.id, url=target, day=previous[0], count=1)
    for i in range(12):
        _ga4_page(db, client_a.id, url=f"https://example.com/old-{i}", day=previous[0], sessions=500, views=600)
    db.commit()
    row = _top_pages(db, client_a.id, None, current, lead_events=["generate_lead"], limit=1, previous_ga4_period=previous)[0]
    assert row["page"] == target
    assert row["previous_ga4_sessions"] == 2
    assert row["previous_ga4_key_events"] == 1
    assert row["previous_lead_events_per_100_sessions"] == 50


def test_page_comparison_missing_coverage_is_not_a_zero(db, client_a):
    from app.services.dashboard import _top_pages
    window = (date(2026, 9, 1), date(2026, 9, 30))
    _ga4_page(db, client_a.id, url="https://example.com/new", day=window[0], sessions=10, views=10)
    db.commit()
    row = _top_pages(db, client_a.id, None, window, lead_events=["generate_lead"])[0]
    assert row["previous_ga4_sessions"] is None
    assert row["previous_ga4_key_events"] is None
    # Only a verified, complete prior window allows a missing page to be zero.
    row = _top_pages(db, client_a.id, None, window, lead_events=["generate_lead"], previous_ga4_period=(date(2026, 8, 2), date(2026, 8, 31)))[0]
    assert row["previous_ga4_sessions"] == 0
    assert row["previous_ga4_key_events"] == 0
    assert row["previous_lead_events_per_100_sessions"] is None


def test_service_reporting_channel_path_loads_coverage_helper(db, client_a, monkeypatch):
    from app.services.dashboard import _channel_models
    from app.models.ga4 import Ga4NativeChannelObservation
    from app.services import service_reporting

    client_a.service_reporting = {"organiciq": True, "ad_accelerator": False}
    db.flush()
    monkeypatch.setattr(service_reporting, "has_native_coverage", lambda *args: True)
    traffic, events, filters = _channel_models(
        db, client_a.id, (date(2026, 9, 1), date(2026, 9, 30))
    )
    assert traffic is Ga4NativeChannelObservation
    assert events is Ga4NativeChannelObservation
    assert len(filters) == 1


def _llm_run(db, client_id, day, answers):
    """A completed LLM-tracker run on `day`; answers are (platform, query, visibility_type, url_cited, asked_by_name)."""
    from datetime import datetime, timezone
    from app.models.llm_visibility import LlmResponse, LlmRun

    run = LlmRun(id=uuid4(), client_id=client_id, status="completed", platforms=["openai", "gemini"], started_at=datetime(day.year, day.month, day.day, 9, tzinfo=timezone.utc))
    db.add(run)
    db.flush()
    for platform, query, vis, cited, named in answers:
        db.add(LlmResponse(run_id=run.id, client_id=client_id, query_text=query, platform=platform, visibility_type=vis, brand_mentioned=vis in ("Mentioned", "Cited + Mentioned"), url_cited=cited, asked_by_name=named, competitors_mentioned=[]))
    db.flush()
    return run


def test_dashboard_search_goals_are_search_console_only_with_bing_beside(db, client_a):
    """The impressions and clicks goals are Search Console goals: Bing is reported beside them, never added in."""
    from app.models.bing_stats import FactBingQueryStat

    start, end = date(2026, 6, 1), date(2026, 6, 30)
    client_a.baseline_as_of = date(2026, 6, 1)
    client_a.baseline_projection_json = {
        "baseline_as_of": "2026-06-01",
        "checkpoints": [{"month": 0, "monthly_leads": 10}, {"month": 3, "monthly_leads": 20, "monthly_gsc_impressions": 3000, "monthly_gsc_clicks": 300}],
    }
    _watermark(db, client_a.id, "gsc_pages", end)
    db.add(FactGscDaily(client_id=client_a.id, gsc_site_url="sc-domain:example.com", date=date(2026, 6, 10),
                        clicks=Decimal("30"), impressions=Decimal("1500"), ctr=Decimal("0.02"), average_position=Decimal("5")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 6, 8), query="q", query_key="q", impressions=900, clicks=90))
    db.commit()

    payload = build_dashboard(db, client_a, start, end)
    vis, traffic = payload["visibility"], payload["traffic"]
    assert vis["impressions_goal_source"] == "search_console" and traffic["clicks_goal_source"] == "search_console"
    assert (vis["bing_impressions"], traffic["bing_clicks"]) == (900, 90)
    # Google's 1,500 impressions and 30 clicks against the goals, not 2,400 and 120 with Bing's added in.
    assert round(vis["impressions_goal_progress_pct"], 1) == round(1500 / vis["period_impressions_goal"] * 100, 1)
    assert round(traffic["clicks_goal_progress_pct"], 1) == round(30 / traffic["period_clicks_goal"] * 100, 1)
