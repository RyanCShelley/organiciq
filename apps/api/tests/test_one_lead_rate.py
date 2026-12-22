"""One lead rate everywhere: visits with at least one lead ÷ visits, stored by the GA4 sync."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from app.ingestion.ga4.pipeline import run_ga4_job
from app.models.config import ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Traffic
from app.models.job import SyncJob, SyncJobStatus
from app.services import baseline_series as bs
from app.services import lead_rate
from tests.test_ga4_phase3 import _connect_ga4, _ga4_row, _seed_channel_rules, _window

ORG = OrganicChannel.ORGANIC_SEARCH


def _lead_event(db, client, name="generate_lead"):
    db.add(ConversionDefinition(client_id=client.id, event_name=name, conversion_name=name, conversion_type="lead", active=True))
    db.commit()


def _sync(db, client, traffic_rows, event_rows, lead_rows, asked=None):
    start, end = _window(3)
    job = SyncJob(id=uuid4(), client_id=client.id, source="ga4", start_date=start, end_date=end, status=SyncJobStatus.QUEUED)
    db.add(job)
    db.commit()

    def fake_run_report(*, dimensions, metrics, **kwargs):
        if "eventName" in dimensions:
            return event_rows
        if metrics == ["sessions"]:
            if asked is not None:
                asked.append(kwargs.get("dimension_filter"))
            return lead_rows
        return traffic_rows

    with (
        patch("app.ingestion.ga4.fetch.access_token_for_client", return_value="token"),
        patch("app.ingestion.ga4.fetch.run_report", side_effect=fake_run_report),
    ):
        run_ga4_job(db, job)
    return start


def test_the_sync_stores_visits_with_a_lead_beside_visits(db, client_a):
    _connect_ga4(db, client_a)
    _seed_channel_rules(db)
    _lead_event(db, client_a)
    start, _ = _window(3)
    day = start.strftime("%Y%m%d")
    asked: list = []
    _sync(
        db, client_a,
        traffic_rows=[
            _ga4_row([day, "/home", "google", "organic", "Organic Search"], ["10", "8", "20", "7", "95"]),
            _ga4_row([day, "/", "(direct)", "(none)", "Direct"], ["3", "3", "3", "1", "10"]),
        ],
        event_rows=[_ga4_row([day, "/home", "google", "organic", "generate_lead", "Organic Search"], ["5"])],
        # Five leads came from two visits.
        lead_rows=[_ga4_row([day, "/home", "google", "organic", "Organic Search"], ["2"])],
        asked=asked,
    )
    rows = {r.raw_url: r for r in db.query(FactGa4Traffic).filter(FactGa4Traffic.client_id == client_a.id)}
    assert rows["/home"].lead_sessions == Decimal("2")
    assert rows["/"].lead_sessions == Decimal("0")  # measured, none
    assert asked and asked[0]["filter"]["inListFilter"]["values"] == ["generate_lead"]
    m = lead_rate.measure(db, client_a.id, start, start)
    assert m.measured and m.sessions == 13 and m.lead_sessions == 2 and round(m.rate_pct, 2) == round(2 / 13 * 100, 2)


def test_a_row_never_has_more_visits_with_a_lead_than_visits(db, client_a):
    _connect_ga4(db, client_a)
    _seed_channel_rules(db)
    _lead_event(db, client_a)
    day = _window(3)[0].strftime("%Y%m%d")
    _sync(
        db, client_a,
        traffic_rows=[_ga4_row([day, "/home", "google", "organic", "Organic Search"], ["4", "4", "4", "4", "40"])],
        event_rows=[],
        lead_rows=[_ga4_row([day, "/home", "google", "organic", "Organic Search"], ["5"])],
    )
    row = db.query(FactGa4Traffic).filter(FactGa4Traffic.client_id == client_a.id).one()
    assert row.lead_sessions == Decimal("4")


def test_without_lead_events_nothing_is_asked_and_nothing_is_called_zero(db, client_a):
    _connect_ga4(db, client_a)
    _seed_channel_rules(db)
    day = _window(3)[0].strftime("%Y%m%d")
    asked: list = []
    start = _sync(
        db, client_a,
        traffic_rows=[_ga4_row([day, "/home", "google", "organic", "Organic Search"], ["4", "4", "4", "4", "40"])],
        event_rows=[], lead_rows=[], asked=asked,
    )
    assert asked == []
    assert db.query(FactGa4Traffic).filter(FactGa4Traffic.client_id == client_a.id).one().lead_sessions is None
    assert lead_rate.measure(db, client_a.id, start, start).rate_pct is None


def test_an_event_only_exclusion_is_never_asked_for(db, client_a):
    _connect_ga4(db, client_a)
    _seed_channel_rules(db)
    _lead_event(db, client_a)
    _lead_event(db, client_a, "test_submit")
    db.add(LeadExclusion(client_id=client_a.id, event_name="test_submit", reason="QA event"))
    db.commit()
    day = _window(3)[0].strftime("%Y%m%d")
    asked: list = []
    _sync(db, client_a, traffic_rows=[_ga4_row([day, "/home", "google", "organic", "Organic Search"], ["4", "4", "4", "4", "40"])],
        event_rows=[], lead_rows=[], asked=asked)
    assert asked[0]["filter"]["inListFilter"]["values"] == ["generate_lead"]


def _fact(db, client, day, url, sessions, lead_sessions, channel=ORG, source="google"):
    db.add(FactGa4Traffic(client_id=client.id, date=day, raw_url=url, normalized_url=url, channel=channel,
        session_source=source, session_medium="organic", sessions=sessions, active_users=sessions, views=sessions,
        lead_sessions=lead_sessions))


def test_test_leads_by_page_or_source_are_taken_out_of_the_rate(db, client_a):
    d = date(2026, 9, 1)
    _fact(db, client_a, d, "https://x.example/a", 100, 10)
    _fact(db, client_a, d, "https://x.example/qa", 50, 25)
    _fact(db, client_a, d, "https://x.example/b", 50, 5, source="qa-bot")
    db.add(LeadExclusion(client_id=client_a.id, url_pattern="https://x.example/qa", reason="QA page"))
    db.add(LeadExclusion(client_id=client_a.id, session_source="qa-bot", reason="QA bot"))
    db.commit()
    m = lead_rate.measure(db, client_a.id, d, d)
    assert m.sessions == 200 and m.lead_sessions == 10 and m.rate_pct == 5.0


def test_a_period_with_an_unmeasured_row_has_no_rate(db, client_a):
    d = date(2026, 9, 1)
    _fact(db, client_a, d, "https://x.example/a", 100, 10)
    _fact(db, client_a, date(2026, 9, 2), "https://x.example/a", 100, None)
    db.commit()
    assert lead_rate.measure(db, client_a.id, d, d).rate_pct == 10.0
    both = lead_rate.measure(db, client_a.id, d, date(2026, 9, 2))
    assert not both.measured and both.rate_pct is None


# ── the baseline ─────────────────────────────────────────────────────────────


def _months(rates_measured=True):
    out = []
    for i, m in enumerate(["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]):
        out.append(bs.MonthRow(m, 1000.0, 30.0, 400.0, {}, 20.0 if rates_measured else None))
    return out


def test_the_baseline_lead_rate_is_visits_with_a_lead_and_leads_are_still_forecast_as_leads():
    result = bs.analyze(_months(), as_of=date(2026, 6, 30))
    assert result["baseline"]["lead_rate_pct"] == 2.0  # 20 visits with a lead per 1,000 visits
    assert result["baseline"]["leads_per_100_visits"] == 3.0  # 30 leads per 1,000 visits
    assert result["baseline"]["monthly_leads"] == 30.0
    assert result["series"][0]["lead_rate_pct"] == 2.0


def test_goals_start_from_the_low_end_of_the_range():
    result = bs.analyze(_months(), as_of=date(2026, 6, 30))
    low = result["ranges"]["monthly_leads"]["pct"]
    discount = min(low, bs.LEAD_RANGE_PCT) / 100
    assert result["goal_basis"]["monthly_leads"] == round(30.0 * (1 - discount), 2)
    assert result["goal_basis"]["monthly_leads"] < result["baseline"]["monthly_leads"]


def test_without_visits_with_a_lead_there_is_no_rate_and_the_baseline_cannot_be_locked():
    result = bs.analyze(_months(rates_measured=False), as_of=date(2026, 6, 30), acknowledged=["lead_rate_not_measured"])
    assert result["baseline"]["lead_rate_pct"] is None
    assert "lead_rate_not_measured" in result["blockers"] and not result["can_lock"]


def test_a_pasted_csv_can_carry_visits_with_a_lead():
    rows, _ = bs.parse_csv("month,sessions,leads,lead_sessions\n2026-01,1000,30,20\n2026-02,1000,30,\n")
    assert rows[0].lead_sessions == 20 and rows[1].lead_sessions is None
