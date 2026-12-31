from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.models.config import ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.models.user import User, UserClient, UserRole
from tests.conftest import auth_header

AS_OF = date(2025, 12, 28)
CURRENT_START = AS_OF - timedelta(days=27)
PREVIOUS_END = CURRENT_START - timedelta(days=1)
PREVIOUS_START = PREVIOUS_END - timedelta(days=27)
PATH = f"/v2/clients/overview/lead-measurement?as_of={AS_OF}"
PROPERTY = "1234"


def _headers(user, site):
    return {**auth_header(user.email), "X-OrganicIQ-Client-Id": str(site.id)}


def _traffic(db, site, day, channel, sessions, leads, source="test-source"):
    fact = FactGa4Traffic(client_id=site.id, date=day, channel=channel, sessions=sessions, lead_sessions=leads,
                          raw_url="/", normalized_url=f"https://{site.domain}/", session_source=source)
    db.add(fact)
    return fact


def _job(db, site, start, end, *, seq=0, events=None, property_id=PROPERTY,
         status=SyncJobStatus.SUCCESSFUL, through=None, verified=True, path_prefix=None):
    manifest = {"complete": True, "start": str(start), "end": str(end), "property": property_id,
                "lead_events": ["generate_lead"] if events is None else events, "path_prefix": path_prefix}
    manifest.update(timezone=site.timezone, lead_channel_version="paid-first-v1", lead_mismatches={},
                    traffic_dates=[str(start + timedelta(days=i)) for i in range((end-start).days + 1)])
    if verified is not None:
        manifest["lead_sessions_verified"] = verified
    db.add(SyncJob(
        client_id=site.id, source="ga4", start_date=start, end_date=end, status=status,
        started_at=datetime(2025, 12, 30, tzinfo=timezone.utc) + timedelta(minutes=seq),
        created_at=datetime(2025, 12, 30, tzinfo=timezone.utc) + timedelta(minutes=seq),
        validation_status=ValidationStatus.PASSED, fact_watermark=through or end,
        params_json={"ga4_extract": manifest},
    ))


@pytest.fixture
def pilot_site(db, client_a):
    client_a.business_model = "lead_gen"
    integration = db.query(Integration).filter_by(client_id=client_a.id, provider=IntegrationProvider.GA4).one()
    integration.external_property_id = PROPERTY
    integration.connection_status = ConnectionStatus.CONNECTED
    db.add(ConversionDefinition(client_id=client_a.id, event_name="generate_lead", conversion_name="Lead",
                                conversion_type="lead", active=True))
    db.commit()
    return client_a


def _both_periods(db, site):
    for offset in range(56):
        day = PREVIOUS_START + timedelta(days=offset)
        _traffic(db, site, day, OrganicChannel.ORGANIC_SEARCH, 10 if day >= CURRENT_START else 5, 1)
    _job(db, site, PREVIOUS_START, PREVIOUS_END)
    # Two daily pulls can jointly cover the current period. The first ends short of its requested tail.
    _job(db, site, CURRENT_START, AS_OF - timedelta(days=10), seq=1, status=SyncJobStatus.PARTIAL,
         through=AS_OF - timedelta(days=12))
    _job(db, site, AS_OF - timedelta(days=11), AS_OF, seq=2)


def test_pilot_staff_and_client_scope(client, db, client_a, client_b, admin_user, team_user):
    viewer = User(email="pilot-viewer@example.com", name="Pilot Viewer", role=UserRole.CLIENT_VIEWER)
    db.add(viewer)
    db.flush()
    db.add(UserClient(user_id=viewer.id, client_id=client_a.id))
    db.commit()

    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers=auth_header(admin_user.email)).status_code == 400
    assert client.get(PATH, headers=_headers(viewer, client_a)).status_code == 403
    assert client.get(PATH, headers=_headers(team_user, client_b)).status_code == 403
    assert client.get(PATH, headers=_headers(team_user, client_a)).status_code == 200


def test_pilot_read_uses_completed_days_in_client_timezone(client, client_a, admin_user):
    today = datetime.now(ZoneInfo(client_a.timezone)).date()
    path = PATH.split("?")[0]
    headers = _headers(admin_user, client_a)
    assert client.get(f"{path}?as_of={today}", headers=headers).status_code == 422
    response = client.get(path, headers=headers)
    assert response.json()["current"]["end_date"] == str(today - timedelta(days=1))


def test_pilot_measures_sessions_across_all_channels_and_two_periods(client, db, pilot_site, admin_user):
    _both_periods(db, pilot_site)
    _traffic(db, pilot_site, AS_OF, OrganicChannel.AI_REFERRAL, 10, 2)
    _traffic(db, pilot_site, AS_OF, OrganicChannel.DIRECT_UNATTRIBUTED, 10, 1)
    for channel in (OrganicChannel.REFERRAL, OrganicChannel.SOCIAL, OrganicChannel.EMAIL, OrganicChannel.OTHER):
        _traffic(db, pilot_site, AS_OF, channel, 10, 1)
    for channel in (OrganicChannel.PAID_SEARCH, OrganicChannel.PAID_SOCIAL, OrganicChannel.CROSS_NETWORK,
                    OrganicChannel.DISPLAY, OrganicChannel.OTHER_PAID):
        _traffic(db, pilot_site, AS_OF, channel, 10, 2)
    db.add(FactGa4Event(client_id=pilot_site.id, date=AS_OF, channel=OrganicChannel.ORGANIC_SEARCH,
                        event_name="generate_lead", event_count=999, raw_url="/", normalized_url=pilot_site.domain))
    db.add(LeadExclusion(client_id=pilot_site.id, session_source="excluded", reason="Test sessions"))
    _traffic(db, pilot_site, AS_OF, OrganicChannel.ORGANIC_SEARCH, 20, 2, source="excluded")
    db.commit()

    response = client.get(PATH, headers=_headers(admin_user, pilot_site))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["source"] == "ga4"
    assert result["lead_events"] == ["generate_lead"]
    current, previous = result["current"], result["previous"]
    assert (current["start_date"], current["end_date"]) == (str(CURRENT_START), str(AS_OF))
    assert (previous["start_date"], previous["end_date"]) == (str(PREVIOUS_START), str(PREVIOUS_END))
    assert current["status"] == previous["status"] == "measured"
    assert current["non_paid"] == {"sessions": 360, "lead_sessions": 35, "lead_rate_pct": pytest.approx(35/360*100)}
    assert current["organic_search"] == {"sessions": 300, "lead_sessions": 28, "lead_rate_pct": pytest.approx(28/300*100)}
    assert current["ai_referral"] == {"sessions": 10, "lead_sessions": 2, "lead_rate_pct": 20.0}
    assert current["paid"] == {"sessions": 50, "lead_sessions": 10, "lead_rate_pct": 20.0}
    assert previous["non_paid"] == {"sessions": 140, "lead_sessions": 28, "lead_rate_pct": 20.0}
    assert previous["ai_referral"] == {"sessions": 0, "lead_sessions": 0, "lead_rate_pct": None}


@pytest.mark.parametrize("case,expected", [
    ("missing_day", "missing_traffic_days"),
    ("null_leads", "unmeasured_lead_sessions"),
    ("newer_partial", "unverified_coverage"),
    ("historical_event_change", "unverified_coverage"),
    ("historical_property_change", "unverified_coverage"),
    ("historical_path_change", "unverified_coverage"),
    ("unverified_publish", "unverified_coverage"),
    ("legacy_publish", "unverified_coverage"),
    ("mixed_exclusion", "unsupported_exclusion"),
])
def test_pilot_withholds_unverified_periods(client, db, pilot_site, admin_user, case, expected):
    _both_periods(db, pilot_site)
    if case == "missing_day":
        db.flush()
        db.query(FactGa4Traffic).filter_by(client_id=pilot_site.id, date=PREVIOUS_END).delete()
    elif case == "null_leads":
        _traffic(db, pilot_site, PREVIOUS_END, OrganicChannel.OTHER, 10, None)
    elif case == "newer_partial":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=3, status=SyncJobStatus.PARTIAL,
             through=PREVIOUS_END - timedelta(days=1))
    elif case == "historical_event_change":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=1, events=["old_form"])
    elif case == "historical_property_change":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=3, property_id="5678")
    elif case == "historical_path_change":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=3, path_prefix="/services")
    elif case == "unverified_publish":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=3, verified=False)
    elif case == "legacy_publish":
        _job(db, pilot_site, PREVIOUS_START, PREVIOUS_END, seq=3, verified=None)
    elif case == "mixed_exclusion":
        db.add(LeadExclusion(client_id=pilot_site.id, event_name="generate_lead", date_to=PREVIOUS_END,
                             reason="An event-specific exclusion"))
    db.commit()

    response = client.get(PATH, headers=_headers(admin_user, pilot_site))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["current"]["status"] == "measured"
    assert result["previous"]["status"] == expected
    assert all(result["previous"][key] is None for key in ("non_paid", "organic_search", "ai_referral", "paid"))


@pytest.mark.parametrize("case,expected", [
    ("both", "unsupported_business_model"),
    ("purchase", "unsupported_purchase_event"),
    ("no_events", "no_lead_events"),
    ("disconnected", "unverified_coverage"),
    ("remeasuring", "remeasuring"),
])
def test_pilot_withholds_ineligible_clients(client, db, pilot_site, admin_user, case, expected):
    if case == "both":
        pilot_site.business_model = "both"
    elif case == "purchase":
        db.query(ConversionDefinition).filter_by(client_id=pilot_site.id).update({"event_name": "purchase"})
    elif case == "no_events":
        db.query(ConversionDefinition).filter_by(client_id=pilot_site.id).delete()
    elif case == "disconnected":
        db.query(Integration).filter_by(client_id=pilot_site.id, provider=IntegrationProvider.GA4).update(
            {"connection_status": ConnectionStatus.NOT_CONNECTED},
        )
    elif case == "remeasuring":
        db.add(SyncJob(client_id=pilot_site.id, source="ga4", start_date=PREVIOUS_START, end_date=AS_OF,
                       status=SyncJobStatus.QUEUED, params_json={"lead_remeasure": True}))
    db.commit()

    response = client.get(PATH, headers=_headers(admin_user, pilot_site))
    assert response.status_code == 200, response.text
    for period in (response.json()["current"], response.json()["previous"]):
        assert period["status"] == expected
        assert period["non_paid"] is None

def test_explicit_empty_day_and_late_default(client, db, pilot_site, admin_user):
    _both_periods(db, pilot_site)
    db.flush()
    job = db.query(SyncJob).filter_by(client_id=pilot_site.id, source="ga4", end_date=AS_OF).one()
    manifest = dict(job.params_json["ga4_extract"])
    manifest["traffic_dates"] = manifest["traffic_dates"][:-1]
    job.params_json = {"ga4_extract": manifest}
    db.query(FactGa4Traffic).filter_by(client_id=pilot_site.id, date=AS_OF).delete()
    db.commit()
    result = client.get(PATH.split("?")[0], headers=_headers(admin_user, pilot_site)).json()
    assert result["current"]["end_date"] == str(AS_OF)
    assert result["current"]["non_paid"]["sessions"] == 270
    assert result["requested_end"] != str(AS_OF)
    assert result["fallback_reason"] == "unverified_coverage"


@pytest.mark.parametrize("case", ["early", "mismatch"])
def test_rejects_only_the_affected_period(client, db, pilot_site, admin_user, case):
    _both_periods(db, pilot_site)
    _job(db, pilot_site, PREVIOUS_START, AS_OF, seq=10)
    db.flush()
    job = db.query(SyncJob).filter_by(client_id=pilot_site.id, start_date=PREVIOUS_START, end_date=AS_OF).one()
    if case == "early":
        db.query(SyncJob).filter(SyncJob.client_id == pilot_site.id, SyncJob.id != job.id).delete()
        job.started_at = datetime(2025, 12, 28, 10, tzinfo=ZoneInfo(pilot_site.timezone))
    else:
        job.params_json = {"ga4_extract": {**job.params_json["ga4_extract"], "lead_mismatches": {str(AS_OF): 1}}}
    db.commit()
    result = client.get(PATH, headers=_headers(admin_user, pilot_site)).json()
    assert result["current"]["status"] == ("lead_mismatch" if case == "mismatch" else "unverified_coverage")
    assert result["previous"]["status"] == "measured"
    latest = client.get(PATH.split("?")[0], headers=_headers(admin_user, pilot_site)).json()
    assert latest["current"]["end_date"] == str(AS_OF - timedelta(days=1))


def test_invalid_timezone(client, db, pilot_site, admin_user):
    pilot_site.timezone = "invalid/zone"
    db.commit()
    assert client.get(PATH, headers=_headers(admin_user, pilot_site)).status_code == 422
