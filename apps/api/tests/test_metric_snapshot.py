"""The before/after snapshot for re-pulling a client's history: what it records and how it reports what moved."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from app import metric_snapshot as ms
from app.models.config import ConversionDefinition, LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.gsc import FactGscDaily


def _seed(db, client, organic_sessions):
    client.business_model = "lead_gen"
    db.add(ConversionDefinition(client_id=client.id, event_name="generate_lead", conversion_name="Form", conversion_type="lead"))
    db.add(LeadExclusion(client_id=client.id, url_pattern="/test", reason="QA"))
    for channel, sessions in ((OrganicChannel.ORGANIC_SEARCH, organic_sessions), (OrganicChannel.DIRECT_UNATTRIBUTED, 50)):
        db.add(FactGa4Traffic(id=uuid4(), client_id=client.id, date=date(2026, 10, 5), raw_url="/", normalized_url=f"/{channel.value}",
                              session_source="s", session_medium="m", channel=channel, sessions=Decimal(sessions), engaged_sessions=Decimal(10)))
    for url, n in (("/contact", 4), ("/test", 9)):
        db.add(FactGa4Event(id=uuid4(), client_id=client.id, date=date(2026, 10, 5), raw_url=url, normalized_url=url, session_source="google",
                            session_medium="organic", channel=OrganicChannel.ORGANIC_SEARCH, event_name="generate_lead", event_count=Decimal(n)))
    db.add(FactGscDaily(client_id=client.id, gsc_site_url="sc-domain:x", date=date(2026, 10, 5), impressions=1000, clicks=20, ctr=0.02, average_position=8))
    db.commit()


def test_a_snapshot_records_each_months_numbers_with_the_current_definitions(db, client_a, tmp_path):
    _seed(db, client_a, 100)
    snap = ms.snapshot(db, client_a, ms._months("2026-09:2026-10"))
    october = snap["months"]["2026-10"]
    assert october["ga4"]["sessions"] == 150 and october["ga4"]["sessions_by_channel"]["organic_search"] == 100
    assert october["ga4"]["leads"] == 4  # the test-form lead is excluded
    assert october["gsc"]["clicks"] == 20 and october["gsc"]["position"] == 8
    assert snap["months"]["2026-09"]["ga4"]["sessions"] is None
    files = ms.export_raw(db, client_a, ["2026-10"], tmp_path)
    assert [p.name for p in files] == ["facts_ga4_traffic.csv", "facts_ga4_events.csv"]
    assert len(files[0].read_text().strip().splitlines()) == 3  # header and two rows


def test_compare_lists_only_what_moved_and_by_how_much():
    before = {"months": {"2026-10": {"ga4": {"sessions": 150, "sessions_by_channel": {"organic_search": 100}}, "gsc": {"clicks": 20}}}}
    after = {"months": {"2026-10": {"ga4": {"sessions": 150, "sessions_by_channel": {"organic_search": 120}}, "gsc": {"clicks": 20}}}}
    assert ms.compare(before, after) == [{"month": "2026-10", "metric": "ga4.sessions_by_channel.organic_search", "before": 100, "after": 120, "delta": 20, "pct": 20.0}]


def test_months_accepts_a_range_or_a_list():
    assert ms._months("2026-11:2027-01") == ["2026-11", "2026-12", "2027-01"]
    assert ms._months("2026-09, 2026-10") == ["2026-09", "2026-10"]
