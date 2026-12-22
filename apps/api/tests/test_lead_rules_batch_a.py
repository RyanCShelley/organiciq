"""Leads and lead rates: test leads stay out everywhere, lead events never include engagement, and changing
the lead events re-pulls GA4 history while every lead rate reads "remeasuring"."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from app.models.config import ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Event, FactGa4Traffic, Ga4NativeChannelObservation as Native
from app.models.job import SyncJob, SyncJobStatus
from app.services import lead_conversions, lead_rate, lead_remeasure
from app.services.lead_exclusions import not_excluded
from app.services.lead_measurements import session_lead_measurement
from tests.conftest import client_header
from tests.test_consulting_performance import seed as seed_performance

ORG = OrganicChannel.ORGANIC_SEARCH


# ── test leads ───────────────────────────────────────────────────────────────


def test_monthly_performance_report_leaves_test_leads_out(db, client_a):
    from app.services import consulting_performance as cp

    seed_performance(db, client_a)
    db.add(LeadExclusion(client_id=client_a.id, url_pattern="https://clienta.example/ai", reason="test form"))
    db.add(LeadExclusion(client_id=client_a.id, event_name="form_submit", date_from=date(2026, 10, 1), reason="QA form"))
    db.commit()
    out = cp.build(db, client_a, "2026-10")
    # 155 in October: 80 QA form submissions and 5 from the test page are left out.
    assert out["outcomes"]["conversions"]["value"] == 70
    rows = {r["label"]: r for r in out["ai_assistants"]}
    assert not rows["ChatGPT"]["key_actions"]  # none left: shown as no key actions
    assert out["landing_pages"][0]["key_actions"] == 70


def _native_rows(db, client, source, url, leads):
    common = dict(client_id=client.id, date=date(2026, 9, 10), raw_url=url, normalized_url=url, channel=ORG,
        session_source=source, session_medium="organic", session_default_channel_group="Organic Search")
    db.add_all([Native(**common, event_name="", sessions=10), Native(**common, event_name="lead", event_count=leads)])


def test_test_lead_rules_apply_to_native_channel_rows(db, client_a):
    from sqlalchemy import func

    _native_rows(db, client_a, "google", "https://x.test/real", 4)
    _native_rows(db, client_a, "qa-bot", "https://x.test/real", 7)
    _native_rows(db, client_a, "google", "https://x.test/test-form", 5)
    db.add(LeadExclusion(client_id=client_a.id, session_source="qa-bot", reason="QA"))
    db.add(LeadExclusion(client_id=client_a.id, url_pattern="https://x.test/test*", reason="test page"))
    db.commit()
    total = (
        db.query(func.sum(Native.event_count))
        .filter(Native.client_id == client_a.id, Native.event_name == "lead", not_excluded(db, client_a.id, Native))
        .scalar()
    )
    assert total == 4


def test_service_reporting_leaves_test_leads_out_of_native_rows(db, client_a):
    from app.models.config import OrganicChannel as C
    from app.services.service_reporting import build_service_reporting
    from tests.test_service_reporting import DAY, job, native

    client_a.service_reporting = {"organiciq": True, "ad_accelerator": False}
    job(db, client_a)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.add_all(native(client_a, C.ORGANIC_SEARCH, 40, 3, "google", "Organic Search"))
    db.add_all(native(client_a, C.AI_REFERRAL, 10, 1, "chatgpt.com", "Referral"))
    db.add(LeadExclusion(client_id=client_a.id, session_source="chatgpt.com", reason="our own testing"))
    db.flush()
    result = build_service_reporting(db, client_a, (DAY, DAY), None)
    assert result["combined"]["lead_events"]["current"] == 3
    assert result["ai_sources"][0]["lead_events"] == 0


# ── lead events never include engagement ─────────────────────────────────────


def test_sync_never_turns_an_engagement_event_into_a_lead(db, client_a):
    db.add(ConversionDefinition(client_id=client_a.id, event_name="scroll", conversion_name="Scroll", conversion_type="engagement", active=True))
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    change = lead_conversions.diff(db, client_a.id, ["generate_lead", "scroll", "call_click"])
    assert change["add"] == ["call_click"] and change["engagement"] == ["scroll"]
    lead_conversions.sync(db, client_a.id, ["generate_lead", "scroll", "call_click"])
    db.commit()
    scroll = db.query(ConversionDefinition).filter_by(client_id=client_a.id, event_name="scroll").one()
    assert scroll.conversion_type == "engagement"
    assert "scroll" not in lead_conversions.counted_events(db, client_a)
    assert sorted(lead_conversions.counted_events(db, client_a)) == ["call_click", "generate_lead"]


def test_counted_from_is_the_one_rule():
    defs = [("buy", "ecommerce"), ("form", "lead"), ("call", "call"), ("scroll", "engagement")]
    assert lead_conversions.counted_from("ecommerce", defs) == ["buy"]
    assert lead_conversions.counted_from("ecommerce", defs[1:]) == ["form", "call"]
    assert lead_conversions.counted_from("both", defs) == ["buy", "form", "call"]
    assert lead_conversions.counted_from("lead_gen", defs) == ["form", "call"]


# ── automatic remeasure ──────────────────────────────────────────────────────


def _stored_history(db, client, days=40):
    today = date.today()
    for back in range(days, 2, -1):
        db.add(FactGa4Traffic(client_id=client.id, date=today - timedelta(days=back), raw_url="/", normalized_url="/",
            session_source="google", session_medium="organic", channel=ORG, sessions=10, lead_sessions=Decimal(1)))
    db.commit()
    return today - timedelta(days=days)


def _measured_job(db, client, events, status=SyncJobStatus.SUCCESSFUL):
    today = date.today()
    job = SyncJob(client_id=client.id, source="ga4", start_date=today - timedelta(days=5), end_date=today - timedelta(days=2),
        status=status, params_json={"ga4_extract": {"lead_events": events}})
    db.add(job)
    db.commit()
    return job


def _ga4_jobs(db, client):
    return db.query(SyncJob).filter_by(client_id=client.id, source="ga4").order_by(SyncJob.created_at).all()


def test_changing_lead_events_queues_a_repull_and_rates_read_remeasuring(client, db, client_a, admin_user):
    earliest = _stored_history(db, client_a)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    _measured_job(db, client_a, ["generate_lead"])
    start, end = date.today() - timedelta(days=30), date.today() - timedelta(days=3)
    assert session_lead_measurement(db, client_a, start, end)["status"] == "measured"

    headers = client_header(client_a.id, admin_user.email)
    res = client.put("/admin/conversion-definitions", headers=headers, json=[
        {"event_name": "generate_lead", "conversion_name": "Lead", "conversion_type": "lead"},
        {"event_name": "call_click", "conversion_name": "Call", "conversion_type": "call"},
    ])
    assert res.status_code == 200, res.text
    db.expire_all()
    remeasure = [j for j in _ga4_jobs(db, client_a) if (j.params_json or {}).get("lead_remeasure")]
    assert len(remeasure) == 1
    assert remeasure[0].status == SyncJobStatus.QUEUED
    assert remeasure[0].start_date == earliest  # the whole stored history
    assert remeasure[0].end_date == date.today() - timedelta(days=2)

    m = session_lead_measurement(db, client_a, start, end)
    assert m["status"] == "remeasuring" and m["conversion_rate_pct"] is None
    assert m["reason"] == lead_rate.REMEASURING
    rate = lead_rate.measure(db, client_a.id, start, end)
    assert rate.rate_pct is None and rate.as_dict()["lead_rate_status"] == "remeasuring"
    assert all(r.remeasuring for r in lead_rate.grouped(db, client_a.id, start, end, FactGa4Traffic.date).values())

    # The re-pull lands, measured with the new events: the rate is back.
    remeasure[0].status = SyncJobStatus.SUCCESSFUL
    remeasure[0].params_json = {**remeasure[0].params_json, "ga4_extract": {"lead_events": ["call_click", "generate_lead"]}}
    db.commit()
    assert session_lead_measurement(db, client_a, start, end)["status"] == "measured"


def test_saving_the_same_lead_events_queues_nothing(client, db, client_a, admin_user):
    _stored_history(db, client_a)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    headers = client_header(client_a.id, admin_user.email)
    res = client.put("/admin/conversion-definitions", headers=headers, json=[
        {"event_name": "generate_lead", "conversion_name": "Renamed", "conversion_type": "lead"},
    ])
    assert res.status_code == 200
    assert _ga4_jobs(db, client_a) == []


def test_only_a_rule_removing_an_event_needs_a_repull(client, db, client_a, admin_user):
    _stored_history(db, client_a)
    for name in ("generate_lead", "test_lead"):
        db.add(ConversionDefinition(client_id=client_a.id, event_name=name, conversion_name=name, conversion_type="lead", active=True))
    db.commit()
    headers = client_header(client_a.id, admin_user.email)
    # A page rule is applied when rates are read: nothing to re-pull.
    res = client.put("/admin/lead-exclusions", headers=headers, json=[{"url_pattern": "/test*", "reason": "test page"}])
    assert res.status_code == 200
    assert _ga4_jobs(db, client_a) == []
    # A rule removing an event changes what GA4 is asked.
    res = client.put("/admin/lead-exclusions", headers=headers, json=[
        {"url_pattern": "/test*", "reason": "test page"}, {"event_name": "test_lead", "reason": "QA event"},
    ])
    assert res.status_code == 200
    db.expire_all()
    jobs = _ga4_jobs(db, client_a)
    assert len(jobs) == 1 and jobs[0].params_json["lead_remeasure"] is True


def test_baseline_lead_conversions_route_queues_the_repull(client, db, client_a, admin_user):
    _stored_history(db, client_a)
    headers = client_header(client_a.id, admin_user.email)
    res = client.post(f"/clients/{client_a.id}/baseline/lead-conversions", headers=headers, json={"lead_events": ["generate_lead"]})
    assert res.status_code == 200, res.text
    db.expire_all()
    assert [j.params_json.get("lead_remeasure") for j in _ga4_jobs(db, client_a)] == [True]


def test_a_queued_ga4_pull_is_widened_and_marked_instead(db, client_a):
    earliest = _stored_history(db, client_a)
    daily = _measured_job(db, client_a, [], status=SyncJobStatus.QUEUED)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    out = lead_remeasure.queue_if_changed(db, client_a, [], "Lead events changed")
    assert out["status"] == "queued" and out["job_id"] == str(daily.id)
    db.refresh(daily)
    assert daily.start_date == earliest and daily.params_json["lead_remeasure"] is True
    assert len(_ga4_jobs(db, client_a)) == 1


def test_a_change_during_a_running_pull_is_queued_when_it_ends(db, client_a):
    _stored_history(db, client_a)
    running = _measured_job(db, client_a, [], status=SyncJobStatus.FETCHING)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    assert lead_remeasure.queue_if_changed(db, client_a, [], "Lead events changed") == {"status": "after_running_pull"}
    assert len(_ga4_jobs(db, client_a)) == 1
    # Its manifest has the old events, so rates already read remeasuring.
    assert lead_remeasure.in_progress(db, client_a)
    running.status = SyncJobStatus.SUCCESSFUL
    db.commit()
    assert lead_remeasure.after_job(db, running.id)["status"] == "queued"
    jobs = _ga4_jobs(db, client_a)
    assert len(jobs) == 2 and jobs[-1].params_json["lead_remeasure"] is True


def test_a_failed_remeasure_keeps_remeasuring_and_the_daily_cycle_retries_it(db, client_a):
    from app.models.integration import Integration, IntegrationProvider
    from app.services.daily_sync import enqueue_daily_syncs

    earliest = _stored_history(db, client_a)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    failed = _measured_job(db, client_a, ["generate_lead"], status=SyncJobStatus.FAILED)
    failed.params_json = {**failed.params_json, "lead_remeasure": True}
    integration = db.query(Integration).filter_by(client_id=client_a.id, provider=IntegrationProvider.GA4).one()
    integration.external_property_id = "properties/1"
    db.commit()
    assert lead_remeasure.in_progress(db, client_a)
    # No re-pull is retried straight after a failure (it would loop); the daily cycle does it.
    assert lead_remeasure.after_job(db, failed.id) is None
    enqueue_daily_syncs(db)
    retry = [j for j in _ga4_jobs(db, client_a) if j.status == SyncJobStatus.QUEUED]
    assert len(retry) == 1 and retry[0].params_json["lead_remeasure"] is True and retry[0].start_date == earliest


def test_no_stored_history_means_nothing_to_remeasure(db, client_a):
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    assert lead_remeasure.queue_if_changed(db, client_a, [], "x") == {"status": "nothing_stored"}
    assert _ga4_jobs(db, client_a) == []


def test_focus_leads_list_says_it_is_remeasuring(db, client_a):
    _stored_history(db, client_a)
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead", conversion_type="lead", active=True))
    db.commit()
    _measured_job(db, client_a, ["old_event"])
    assert lead_rate.unavailable_reason(db, client_a.id) == lead_rate.REMEASURING


# ── the baseline's live lead measurement ─────────────────────────────────────


def test_live_baseline_measurement_applies_test_lead_rules(db, client_a, monkeypatch):
    from app.services import baseline_series

    from tests.test_ga4_phase3 import _connect_ga4

    _connect_ga4(db, client_a)
    db.add(LeadExclusion(client_id=client_a.id, event_name="qa_event", reason="QA event"))
    db.add(LeadExclusion(client_id=client_a.id, url_pattern="https://clienta.example/test*", reason="test page"))
    db.add(LeadExclusion(client_id=client_a.id, session_source="qa-bot", date_from=date(2026, 9, 1), reason="bot"))
    db.commit()
    asked: dict = {}

    def rows(**kwargs):
        asked.update(kwargs)
        return [
            (date(2026, 8, 3), "/", "google", 5),
            (date(2026, 8, 4), "/", "qa-bot", 2),  # before the bot rule's dates: counts
            (date(2026, 9, 3), "/", "qa-bot", 9),  # the bot: out
            (date(2026, 9, 3), "/test-form", "google", 4),  # the test page: out
            (date(2026, 9, 4), "/contact", "google", 3),
        ]

    monkeypatch.setattr("app.ingestion.ga4.lead_sessions.fetch_lead_session_rows", rows)
    monkeypatch.setattr("app.ingestion.google_credentials.access_token_for_client", lambda db, cid: "t")
    monkeypatch.setattr("app.ingestion.google_credentials.client_has_google_credentials", lambda db, cid: True)
    out = baseline_series._live_monthly_lead_sessions(db, client_a, ["generate_lead", "qa_event"], date(2026, 8, 1), date(2026, 9, 30))
    assert asked["lead_events"] == ["generate_lead"]
    assert out == {"2026-08": 7, "2026-09": 3}


# ── labels and the monthly review ────────────────────────────────────────────


def test_monthly_review_shows_lead_rate_and_revenue_for_ecommerce():
    from app.services.monthly_review import assemble

    current = {"conversions": {"session_lead_rate": {"current": None}, "session_measurement": {
        "status": "remeasuring", "reason": lead_rate.REMEASURING}}}
    out = assemble(current, {}, month="2026-11", model="ecommerce", revenue={"status": "unavailable", "reason": "x"})
    assert out["shows_revenue"] is True
    assert out["conversion_rate_status"] == "remeasuring" and out["conversion_rate_reason"] == lead_rate.REMEASURING
    lead_gen = assemble({}, {}, month="2026-11", model="lead_gen", revenue=None)
    assert lead_gen["shows_revenue"] is False and lead_gen["conversion_rate_reason"] is None
    assert assemble({}, {}, month="2026-11", model="both", revenue=None)["shows_revenue"] is True


def test_bi_names_events_per_visit_honestly(db, client_a):
    from app.services import bi

    day = date(2026, 9, 10)
    db.add(FactGa4Traffic(client_id=client_a.id, date=day, raw_url="/", normalized_url="/", session_source="google",
        session_medium="organic", channel=ORG, sessions=10))
    db.add(FactGa4Event(client_id=client_a.id, date=day, raw_url="/", normalized_url="/", session_source="google",
        session_medium="organic", channel=ORG, event_name="generate_lead", event_count=5))
    db.commit()
    rows = bi.channels(db, client_a, day, day, ["generate_lead"])
    assert rows[0]["lead_events_per_100_visits"] == rows[0]["conversion_rate"]


def test_ask_the_data_knows_the_rules(db, client_a):
    from app.ask import engine, schema

    for rule in ("engagement NEVER counts", "lead_exclusions", "sum(facts_ga4_traffic.lead_sessions)", "Never average a ctr",
            "active_users", "gsc_site_url", "NEVER add their clicks or impressions together", "primary engine"):
        assert rule in engine.NOTES, rule
    assert "lead_exclusions" in schema.TABLES and "ser_site_engines" in schema.TABLES
    facts = engine.client_facts(db, client_a)
    assert "business model" in facts and "SE Ranking engine" in facts
