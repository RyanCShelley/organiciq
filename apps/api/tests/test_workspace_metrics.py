from datetime import date, timedelta

import pytest

from app.models.config import OrganicChannel
from app.models.ga4 import FactGa4Event
from app.models.gsc import FactGscDaily
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob
from app.services.workspace_metrics import report
from tests.test_pilot_lead_measurement import (
    AS_OF,
    CURRENT_START,
    PREVIOUS_END,
    PREVIOUS_START,
    _both_periods,
    _job,
    _traffic,
    pilot_site,
)

PRIMARY = "sc-domain:authoritative.example"
SECONDARY = "https://authoritative.example/"


def _google(db, client, *, skip_day=None):
    connection = db.query(Integration).filter_by(client_id=client.id, provider=IntegrationProvider.GSC).one()
    connection.connection_status = ConnectionStatus.CONNECTED
    connection.external_property_id = PRIMARY
    connection.gsc_secondary_site_urls = [SECONDARY]
    for offset in range(56):
        day = PREVIOUS_START + timedelta(days=offset)
        for listing, clicks, impressions in ((PRIMARY, 1, 9), (SECONDARY, 3, 20), ("sc-domain:old.example", 9, 30)):
            if day == skip_day and listing == PRIMARY:
                continue
            db.add(FactGscDaily(client_id=client.id, date=day, gsc_site_url=listing,
                                clicks=clicks, impressions=impressions))


def test_report_keeps_dates_and_counts_paid_sessions_once(db, pilot_site, client_b):
    _google(db, pilot_site)
    _google(db, client_b)
    _job(db, pilot_site, PREVIOUS_START, AS_OF)
    for day, channel, sessions, leads in (
        (AS_OF, OrganicChannel.ORGANIC_SEARCH, 5, 1),
        (AS_OF, OrganicChannel.PAID_SEARCH, 5, 2),
        (PREVIOUS_END, OrganicChannel.DIRECT_UNATTRIBUTED, 4, 1),
    ):
        _traffic(db, pilot_site, day, channel, sessions, leads)
    db.add(FactGa4Event(client_id=pilot_site.id, date=AS_OF, channel=OrganicChannel.PAID_SEARCH,
                        event_name="generate_lead", event_count=9, raw_url="/", normalized_url=pilot_site.domain))
    _traffic(db, client_b, AS_OF, OrganicChannel.PAID_SEARCH, 123, 123)
    db.flush()
    job = db.query(SyncJob).filter_by(client_id=pilot_site.id).one()
    job.params_json = {"ga4_extract": {**job.params_json["ga4_extract"], "traffic_dates": [str(PREVIOUS_END), str(AS_OF)]}}
    db.commit()

    result = report(db, pilot_site, AS_OF, google_verified=True, leads_verified=True)
    assert {k: v for k, v in result.items() if k != "metrics"} == {
        "start": str(CURRENT_START), "end": str(AS_OF),
        "previous_start": str(PREVIOUS_START), "previous_end": str(PREVIOUS_END),
    }
    assert {k: x["value"] for k, x in result["metrics"].items()} == {
        "clicks": 28, "impressions": 252, "visits": 10, "leads": 3, "paid_leads": 2, "lead_rate": 30.0,
    }
    assert {k: x["previous"] for k, x in result["metrics"].items()} == {
        "clicks": 28, "impressions": 252, "visits": 4, "leads": 1, "paid_leads": 0, "lead_rate": 25.0,
    }


@pytest.mark.parametrize("check,missing", [
    ("missing_google_day", {"clicks", "impressions"}),
    ("unconfirmed_google", {"clicks", "impressions"}),
    ("unconfirmed_ga4", {"visits", "leads", "paid_leads", "lead_rate"}),
    ("unconfirmed_leads", {"leads", "paid_leads", "lead_rate"}),
    ("unknown_timezone", {"visits", "leads", "paid_leads", "lead_rate"}),
    ("scoped_folder", {"clicks", "impressions", "visits", "leads", "paid_leads", "lead_rate"}),
])
def test_checks_withhold_only_dependent_values(db, pilot_site, check, missing):
    _google(db, pilot_site, skip_day=AS_OF if check == "missing_google_day" else None)
    _both_periods(db, pilot_site)
    if check == "unknown_timezone":
        pilot_site.timezone = "Invalid/Zone"
    if check == "scoped_folder":
        pilot_site.path_prefix = "/one-client"
    db.commit()

    values = report(db, pilot_site, AS_OF, google_verified=check != "unconfirmed_google",
                    leads_verified=check != "unconfirmed_leads", ga4_verified=check != "unconfirmed_ga4")["metrics"]
    assert {key for key, metric in values.items() if metric["value"] is None} == missing
    assert {key for key, metric in values.items() if metric["reason"]} == missing
    if check == "missing_google_day":
        assert values["clicks"]["previous"] == 28


def test_report_withholds_recent_dates_without_silently_shifting(db, client_a):
    today = date.today()
    result = report(db, client_a, today, google_verified=True, leads_verified=True)
    assert result["end"] == str(today)
    assert all(metric["value"] is None and metric["reason"] for metric in result["metrics"].values())


def test_no_visits_keeps_zero_counts_and_no_rate(db, pilot_site):
    _job(db, pilot_site, PREVIOUS_START, AS_OF)
    db.flush()
    job = db.query(SyncJob).filter_by(client_id=pilot_site.id).one()
    job.params_json = {"ga4_extract": {**job.params_json["ga4_extract"], "traffic_dates": []}}
    db.commit()

    metrics = report(db, pilot_site, AS_OF, google_verified=False, leads_verified=True)["metrics"]
    for key in ("visits", "leads", "paid_leads"):
        assert metrics[key]["value"] == 0
        assert metrics[key]["reason"] is None
    assert metrics["lead_rate"]["value"] is None
    assert metrics["lead_rate"]["reason"] == "No visits in this period."
