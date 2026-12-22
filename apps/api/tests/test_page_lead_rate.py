"""A page's lead rate is visits with a lead on that landing page ÷ its visits, measured by GA4."""

from datetime import date
from unittest.mock import Mock

from app.models.config import ChannelRule, ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.integration import Integration, IntegrationProvider
from app.services.lead_measurements import lead_sessions_by_page

START, END = date(2026, 7, 1), date(2026, 9, 30)
ORG = OrganicChannel.ORGANIC_SEARCH


def row(page, sessions, *, source="google", medium="organic", group="Organic Search", day="20260815"):
    return {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "landing_page": page, "source": source, "medium": medium,
        "channel_group": group, "sessions": sessions}


def setup(db, client, monkeypatch, rows):
    db.add(ConversionDefinition(client_id=client.id, event_name="form_submit", conversion_name="Form", conversion_type="lead", active=True))
    db.query(Integration).filter_by(client_id=client.id, provider=IntegrationProvider.GA4).one().external_property_id = "properties/123"
    monkeypatch.setattr("app.services.lead_measurements.client_has_google_credentials", lambda *a: True)
    monkeypatch.setattr("app.services.lead_measurements.access_token_for_client", lambda *a: "t")
    fetch = Mock(return_value=rows)
    monkeypatch.setattr("app.ingestion.ga4.lead_sessions.fetch_lead_sessions_by_landing_page", fetch)
    db.flush()
    return fetch


def test_visits_are_counted_per_landing_page_in_the_channel_asked_for(db, client_a, monkeypatch):
    setup(db, client_a, monkeypatch, [
        row("/services", 3), row("/services", 2, day="20260816"),
        row("/services", 4, source="facebook", medium="paid", group="Paid Social"),
        row("/blog", 1),
    ])
    out = lead_sessions_by_page(db, client_a, START, END, ORG)
    domain = client_a.domain
    assert out["status"] == "measured"
    pages = {u.split(domain, 1)[-1]: n for u, n in out["by_page"].items()}
    assert pages == {"/services": 5, "/blog": 1}
    assert out["lead_events"] == ["form_submit"]


def test_ai_referrals_are_not_organic(db, client_a, monkeypatch):
    db.add(ChannelRule(match_source="chatgpt.com", channel=OrganicChannel.AI_REFERRAL, priority=1, active=True))
    setup(db, client_a, monkeypatch, [row("/a", 2), row("/a", 7, source="chatgpt.com", medium="referral", group="Referral")])
    out = lead_sessions_by_page(db, client_a, START, END, ORG)
    assert sum(out["by_page"].values()) == 2


def test_exclusions_drop_test_leads_and_an_excluded_event_is_never_asked_for(db, client_a, monkeypatch):
    db.add(LeadExclusion(client_id=client_a.id, session_source="qa-tool", reason="QA"))
    db.add(LeadExclusion(client_id=client_a.id, event_name="test_submit", reason="test event"))
    db.add(ConversionDefinition(client_id=client_a.id, event_name="test_submit", conversion_name="Test", conversion_type="lead", active=True))
    fetch = setup(db, client_a, monkeypatch, [row("/a", 2), row("/a", 5, source="qa-tool")])
    out = lead_sessions_by_page(db, client_a, START, END, ORG)
    assert sum(out["by_page"].values()) == 2
    assert fetch.call_args.kwargs["lead_events"] == ["form_submit"]


def test_the_result_is_cached_for_a_day(db, client_a, monkeypatch):
    fetch = setup(db, client_a, monkeypatch, [row("/a", 2)])
    first = lead_sessions_by_page(db, client_a, START, END, ORG)
    second = lead_sessions_by_page(db, client_a, START, END, ORG)
    assert fetch.call_count == 1 and first["by_page"] == second["by_page"]


def test_a_failed_read_is_unavailable_never_zero(db, client_a, monkeypatch):
    setup(db, client_a, monkeypatch, [])
    monkeypatch.setattr("app.ingestion.ga4.lead_sessions.fetch_lead_sessions_by_landing_page", Mock(side_effect=RuntimeError("boom")))
    out = lead_sessions_by_page(db, client_a, START, END, ORG)
    assert out["status"] == "unavailable" and out["by_page"] == {}


def test_no_lead_events_means_not_configured(db, client_a, monkeypatch):
    out = lead_sessions_by_page(db, client_a, START, END, ORG)
    assert out["status"] == "not_configured"


def test_without_a_channel_every_channel_counts(db, client_a, monkeypatch):
    setup(db, client_a, monkeypatch, [row("/a", 2), row("/a", 4, source="facebook", medium="paid", group="Paid Social")])
    assert sum(lead_sessions_by_page(db, client_a, START, END)["by_page"].values()) == 6
