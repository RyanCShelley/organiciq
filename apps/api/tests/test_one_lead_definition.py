"""One definition of a lead and of the lead rate, wherever the app shows them.

A lead is a lead or call conversion (purchase types for ecommerce clients), never an engagement event, and a test
lead caught by an exclusion rule is never counted. The lead rate is visits with a lead ÷ visits, as GA4 measures it,
not events ÷ visits.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from app.models.config import ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Event
from app.services import bi, monthly_review as mr, review_scorecards
from app.services.lead_conversions import counted_events
from app.services.lead_measurements import session_lead_measurement

DAY = date(2026, 11, 10)


def _definitions(db, client):
    db.add_all([
        ConversionDefinition(client_id=client.id, event_name="generate_lead", conversion_name="Form", conversion_type="lead", is_primary=True),
        ConversionDefinition(client_id=client.id, event_name="phone_click", conversion_name="Call", conversion_type="call"),
        ConversionDefinition(client_id=client.id, event_name="scroll_90", conversion_name="Read to the end", conversion_type="engagement"),
    ])


def _event(db, client, name, count, url="/contact"):
    db.add(FactGa4Event(
        id=uuid4(), client_id=client.id, date=DAY, raw_url=f"https://example.com{url}", normalized_url=url,
        session_source="google", session_medium="organic", channel=OrganicChannel.ORGANIC_SEARCH,
        event_name=name, event_count=Decimal(count),
    ))


def test_leads_are_lead_and_call_events_never_engagement(db, client_a):
    client_a.business_model = "lead_gen"
    _definitions(db, client_a)
    db.commit()
    assert sorted(counted_events(db, client_a)) == ["generate_lead", "phone_click"]
    assert counted_events(db, client_a.id) == counted_events(db, client_a)
    # Insights shows the same list, not every active definition.
    assert [e["event"] for e in bi.key_events(db, client_a)] == ["generate_lead", "phone_click"]


def test_insights_and_the_review_count_the_same_leads_and_leave_test_leads_out(db, client_a):
    client_a.business_model = "lead_gen"
    _definitions(db, client_a)
    _event(db, client_a, "generate_lead", 5)
    _event(db, client_a, "generate_lead", 2, url="/test-form")
    _event(db, client_a, "phone_click", 3)
    _event(db, client_a, "scroll_90", 40)
    db.add(LeadExclusion(client_id=client_a.id, url_pattern="/test-form", reason="QA form"))
    db.commit()

    names = [e["event"] for e in bi.key_events(db, client_a)]
    assert bi.totals(db, client_a, DAY, DAY, names)["conversions"] == 8
    top = {r["label"]: r["count"] for r in review_scorecards.top_conversions(db, client_a, "2026-11")}
    assert top == {"Form": 5, "Call": 3}


def test_the_lead_rate_measures_the_same_events_and_is_never_a_made_up_zero(db, client_a):
    client_a.business_model = "lead_gen"
    _definitions(db, client_a)
    db.commit()
    m = session_lead_measurement(db, client_a, DAY, DAY)
    assert m["lead_events"] == ["generate_lead", "phone_click"]
    assert m["conversion_rate_pct"] is None and m["status"] == "no_sessions"  # no visits stored in the test
    t = bi.with_lead_rate(db, client_a, {"sessions": 100, "conversions": 8}, DAY, DAY)
    assert t["lead_rate"] is None and t["lead_rate_status"] == "no_sessions" and t["lead_rate_reason"]


def test_the_review_lead_rate_is_visits_with_a_lead_not_events_per_visit():
    def dash(session_rate, event_rate):
        return {"conversions": {"session_lead_rate": {"current": session_rate}, "lead_rate": {"current": event_rate}}}

    review = mr.assemble(dash(2.5, 9.0), dash(2.0, 7.0), month="2026-11", model="lead_gen", revenue=None)
    assert review["conversion_rate"]["current"] == 2.5 and review["conversion_rate"]["previous"] == 2.0
    unmeasured = mr.assemble(dash(None, 9.0), dash(None, 7.0), month="2026-11", model="lead_gen", revenue=None)
    assert unmeasured["conversion_rate"]["current"] is None
