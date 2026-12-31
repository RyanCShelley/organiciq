from datetime import date

import pytest

from app.ingestion.channels import classify_channel
from app.ingestion.ga4.publish import publish_ga4
from app.models.config import ChannelRule, OrganicChannel
from app.models.ga4 import StagingGa4Traffic
from app.models.job import SyncJob


@pytest.mark.parametrize("source", ["chat.openai.com", "(direct)"])
def test_paid_group_takes_precedence_over_referrer(source):
    assert classify_channel(source, "(none)", [], "Paid Search", paid_first=True) == OrganicChannel.PAID_SEARCH


@pytest.mark.parametrize("page,count,complete,scope,expected", [
    ("/", 2, True, None, True),
    ("/", 2, True, "/other", False),
    ("/", 0, True, None, True),
    ("/", 3, True, None, False),  # capped to the two visits
    ("/other", 1, True, None, False),  # no matching traffic
    ("/", 1, False, None, False),
])
def test_publication_records_lead_coverage(db, client_a, page, count, complete, scope, expected):
    day = date(2026, 12, 1)
    job = SyncJob(client_id=client_a.id, source="ga4", start_date=day, end_date=day,
                  params_json={"ga4_extract": {
                      "timezone": client_a.timezone,
                      "path_prefix": scope, "complete": complete, "start": day.isoformat(), "end": day.isoformat(),
                      "traffic_rows": 1, "event_rows": 0, "lead_rows": 1, "lead_events": ["contact"],
                  }})
    db.add(job)
    db.flush()
    for basis, url, visits in [("legacy", "/", 2), ("lead_sessions", page, count)]:
        db.add(StagingGa4Traffic(client_id=client_a.id, job_id=job.id, raw={}, date=day,
                                 landing_page=url, report_basis=basis, sessions=visits))
    db.flush()
    publish_ga4(db, job)
    db.refresh(job)
    manifest = job.params_json["ga4_extract"]
    assert manifest["lead_sessions_verified"] is (complete and scope is None)
    assert manifest["lead_mismatches"] == ({str(day): 1} if page != "/" or count > 2 else {})
    assert (manifest["lead_sessions_verified"] and not manifest["lead_mismatches"]) is expected
    assert manifest["traffic_dates"] == [str(day)]


def test_paid_medium_with_unassigned_group():
    assert classify_channel("bing", "cpc", [], "Unassigned", paid_first=True) == OrganicChannel.OTHER_PAID


@pytest.mark.parametrize("group", ["", "Unassigned", "(not set)"])
def test_paid_fallback_preserves_specific_paid_rules(group):
    rule = ChannelRule(match_source="google", match_medium="cpc", channel=OrganicChannel.PAID_SEARCH,
                       priority=1, active=True)
    assert classify_channel("google", "cpc", [rule], group, paid_first=True) == OrganicChannel.PAID_SEARCH
    assert classify_channel("bing", "cpc", [rule], group, paid_first=True) == OrganicChannel.OTHER_PAID
