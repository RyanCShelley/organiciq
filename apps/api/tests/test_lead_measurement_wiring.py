"""The dashboard, the engine and triage read one lead rate from the stored GA4 rows."""

from datetime import date
from decimal import Decimal

from app.models.config import ConversionDefinition, OrganicChannel
from app.models.decision import DecisionThreshold
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.job import DataWatermark, ValidationStatus
from app.services.dashboard import build_dashboard
from app.services.decision_measurements import lead_rate_target, measure
from app.services.lead_measurements import session_lead_measurement

START, END = date(2026, 9, 1), date(2026, 9, 30)


def _seed(db, client, *, lead_sessions):
    db.add(ConversionDefinition(client_id=client.id, event_name="lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.add(DataWatermark(client_id=client.id, source="ga4", fact_through_date=END, validation_status=ValidationStatus.PASSED))
    db.add(FactGa4Traffic(client_id=client.id, date=END, raw_url="/", normalized_url="https://example.com/",
        channel=OrganicChannel.ORGANIC_SEARCH, sessions=120, lead_sessions=lead_sessions))
    db.add(FactGa4Event(client_id=client.id, date=END, raw_url="/", normalized_url="https://example.com/",
        channel=OrganicChannel.ORGANIC_SEARCH, event_name="lead", event_count=30))
    db.commit()


def test_dashboard_engine_and_triage_share_one_lead_rate(db, client_a):
    _seed(db, client_a, lead_sessions=12)  # 30 leads from 12 visits
    db.add(DecisionThreshold(client_id=client_a.id, thresholds={"target_lead_rate_pct": 4.5}))
    client_a.baseline_lead_rate_pct = Decimal("20")  # an old (pre-v2) baseline: leads per 100 visits
    db.commit()
    dashboard = build_dashboard(db, client_a, START, END)
    engine = measure(db, client_a, end=END)
    assert dashboard["conversions"]["leads"]["current"] == engine["leads"]["count"] == 30
    assert dashboard["conversions"]["session_lead_rate"]["current"] == engine["leads"]["rate_pct"] == 10
    assert dashboard["conversions"]["lead_rate"]["current"] == 10  # the same number, not 30 ÷ 120
    assert dashboard["conversions"]["lead_sessions"]["current"] == engine["leads"]["lead_sessions"] == 12
    assert dashboard["baseline"]["lead_rate"] is None  # an old baseline's ratio is a different number
    assert lead_rate_target(db, client_a.id) is None
    assert lead_rate_target(db, client_a.id, basis="event") == 4.5
    from app.services.triage_signals import lead_signals

    signals = lead_signals(db, client_a, today=END)
    assert signals.lead_rate == 10 and signals.baseline_lead_rate is None


def test_rows_pulled_before_visits_with_a_lead_were_measured_have_no_rate(db, client_a):
    _seed(db, client_a, lead_sessions=None)
    m = session_lead_measurement(db, client_a, START, END)
    assert m["status"] == "unavailable" and m["conversion_rate_pct"] is None and m["reason"]
    dashboard = build_dashboard(db, client_a, START, END)
    assert dashboard["conversions"]["lead_rate"]["current"] is None


def test_without_lead_events_the_rate_is_not_configured(db, client_b):
    assert session_lead_measurement(db, client_b, START, END)["status"] == "not_configured"
