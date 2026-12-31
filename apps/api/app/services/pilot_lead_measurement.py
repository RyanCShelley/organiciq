"""Read the Organic IQ pilot's 28-day lead-session measurements from stored GA4 facts."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Date, String, cast, func, literal, select, true
from sqlalchemy.orm import Session

from app.core.urls import normalize_path_prefix
from app.models.client import Client
from app.models.config import LeadExclusion, OrganicChannel
from app.models.ga4 import FactGa4Traffic
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.services import lead_rate, lead_remeasure
from app.services.service_reporting import PAID_CHANNELS

WINDOW_DAYS = 28

MeasurementStatus = Literal[
    "measured",
    "unsupported_business_model",
    "unsupported_purchase_event",
    "no_lead_events",
    "remeasuring",
    "unsupported_exclusion",
    "unverified_coverage",
    "missing_traffic_days",
    "lead_mismatch",
    "unmeasured_lead_sessions",
]


class LeadSessionMetrics(BaseModel):
    sessions: int
    lead_sessions: int
    lead_rate_pct: float | None


class LeadSessionPeriod(BaseModel):
    start_date: date
    end_date: date
    status: MeasurementStatus
    visits: int | None = None
    all_channels: LeadSessionMetrics | None = None
    non_paid: LeadSessionMetrics | None = None
    organic_search: LeadSessionMetrics | None = None
    ai_referral: LeadSessionMetrics | None = None
    paid: LeadSessionMetrics | None = None


class PilotLeadMeasurement(BaseModel):
    client_id: UUID
    requested_end: date
    fallback_reason: MeasurementStatus | None = None
    source: Literal["ga4"] = "ga4"
    lead_events: list[str]
    current: LeadSessionPeriod
    previous: LeadSessionPeriod


def _daily_traffic(db: Session, client_id: UUID, start: date, end: date, zone: str):
    sessions, leads, unmeasured = lead_rate.columns(db, client_id)
    daily = (
        db.query(
            FactGa4Traffic.date.label("day"), FactGa4Traffic.channel,
            sessions.label("sessions"), leads.label("leads"), unmeasured.label("unmeasured"),
        )
        .filter(FactGa4Traffic.client_id == client_id, FactGa4Traffic.date.between(start, end))
        .group_by(FactGa4Traffic.date, FactGa4Traffic.channel)
        .subquery()
    )
    days = select((literal(start, Date) + func.generate_series(0, (end-start).days)).label("day")).subquery()
    manifest = SyncJob.params_json["ga4_extract"]
    # Read the facts and their most recent possible publisher in the same DB snapshot.
    # An unverified newer publish may have left older fact rows behind.
    job = (
        select(
            SyncJob.start_date, SyncJob.end_date, SyncJob.fact_watermark,
            cast(func.timezone(zone, SyncJob.started_at), Date).label("pull_date"),
            (manifest["timezone"].astext == zone).label("zone_matches"),
            manifest["lead_channel_version"].astext.label("channel_version"),
            manifest["traffic_dates"].has_key(cast(days.c.day, String)).label("expected_traffic"),
            manifest["lead_mismatches"].has_key(cast(days.c.day, String)).label("mismatch"),
            SyncJob.status.label("job_status"), SyncJob.validation_status,
            manifest["complete"].label("complete"), manifest["property"].astext.label("property_id"),
            manifest["start"].astext.label("manifest_start"), manifest["end"].astext.label("manifest_end"),
            manifest["lead_events"].label("lead_events"),
            manifest["lead_sessions_verified"].label("lead_sessions_verified"),
            manifest["path_prefix"].label("path_prefix"),
        )
        .where(
            SyncJob.client_id == client_id,
            SyncJob.source == "ga4",
            days.c.day.between(SyncJob.start_date, SyncJob.end_date),
            (
                SyncJob.status.in_((SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL,
                                   SyncJobStatus.NORMALIZING, SyncJobStatus.VALIDATING))
                | ((SyncJob.status == SyncJobStatus.FAILED) & SyncJob.params_json.has_key("ga4_extract"))  # noqa: W601
            ),
        )
        .order_by(func.coalesce(SyncJob.started_at, SyncJob.created_at).desc(), SyncJob.id.desc())
        .limit(1)
        .correlate(days)
        .lateral()
    )
    return (db.query(days.c.day, daily.c.channel, daily.c.sessions, daily.c.leads, daily.c.unmeasured, job)
            .select_from(days).outerjoin(job, true()).outerjoin(daily, days.c.day == daily.c.day).all())


def _traffic_verified(row, property_id: str, path_prefix: str | None) -> bool:
    return (
        row.job_status in (SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL)
        and row.validation_status == ValidationStatus.PASSED
        and row.fact_watermark is not None
        and row.day <= row.fact_watermark
        and row.zone_matches and row.pull_date is not None and row.day < row.pull_date
        and row.expected_traffic is (row.channel is not None)
        and row.complete is True
        and row.manifest_start == row.start_date.isoformat()
        and row.manifest_end == row.end_date.isoformat()
        and row.property_id == property_id
        and row.path_prefix == path_prefix
    )


def _metrics(rows) -> LeadSessionMetrics:
    sessions = int(sum(row.sessions for row in rows))
    leads = int(sum(row.leads for row in rows))
    return LeadSessionMetrics(sessions=sessions, lead_sessions=leads, lead_rate_pct=lead_rate.rate_pct(leads, sessions))


def _period(start: date, end: date, rows, events: list[str], property_id: str, path_prefix: str | None,
            mixed_exclusions: list[LeadExclusion], lead_status: MeasurementStatus | None) -> LeadSessionPeriod:
    period = {"start_date": start, "end_date": end}
    rows = [row for row in rows if start <= row.day <= end]
    if len({row.day for row in rows}) != WINDOW_DAYS or any(
        row.expected_traffic and row.channel is None for row in rows
    ):
        return LeadSessionPeriod(**period, status="missing_traffic_days")
    if not all(_traffic_verified(row, property_id, path_prefix) for row in rows):
        return LeadSessionPeriod(**period, status="unverified_coverage")
    period["visits"] = int(sum(row.sessions for row in rows if row.channel is not None))
    if lead_status is not None:
        return LeadSessionPeriod(**period, status=lead_status)
    if any((rule.date_from is None or rule.date_from <= end) and (rule.date_to is None or rule.date_to >= start)
           for rule in mixed_exclusions):
        return LeadSessionPeriod(**period, status="unsupported_exclusion")
    if any(row.mismatch for row in rows):
        return LeadSessionPeriod(**period, status="lead_mismatch")
    if not all(row.channel_version == "paid-first-v1" and row.mismatch is False
               and row.lead_sessions_verified is True and row.lead_events == events for row in rows):
        return LeadSessionPeriod(**period, status="unverified_coverage")
    if any(row.unmeasured for row in rows):
        return LeadSessionPeriod(**period, status="unmeasured_lead_sessions")
    rows = [row for row in rows if row.channel is not None]
    return LeadSessionPeriod(
        **period,
        status="measured",
        all_channels=_metrics(rows),
        non_paid=_metrics([row for row in rows if row.channel not in PAID_CHANNELS]),
        organic_search=_metrics([row for row in rows if row.channel == OrganicChannel.ORGANIC_SEARCH]),
        ai_referral=_metrics([row for row in rows if row.channel == OrganicChannel.AI_REFERRAL]),
        paid=_metrics([row for row in rows if row.channel in PAID_CHANNELS]),
    )


def measure_pilot_leads(db: Session, client: Client, *, as_of: date, latest: bool = False,
                        leads_verified: bool = True) -> PilotLeadMeasurement:
    current_end = as_of
    current_start = current_end - timedelta(days=WINDOW_DAYS - 1)
    previous_end = current_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=WINDOW_DAYS - 1)
    events = lead_remeasure.events_to_measure(db, client) if client.business_model == "lead_gen" else []

    status: MeasurementStatus | None = None
    if client.business_model != "lead_gen":
        status = "unsupported_business_model"
    elif {"purchase", "in_app_purchase", "ecommerce_purchase"}.intersection(events):
        status = "unsupported_purchase_event"
    elif not events:
        status = "no_lead_events"
    elif lead_remeasure.in_progress(db, client):
        status = "remeasuring"
    elif not leads_verified:
        status = "unverified_coverage"
    property_id = db.query(Integration.external_property_id).filter(
        Integration.client_id == client.id, Integration.provider == IntegrationProvider.GA4,
        Integration.connection_status == ConnectionStatus.CONNECTED,
    ).scalar()
    if not property_id:
        status = status or "unverified_coverage"
        return PilotLeadMeasurement(
            client_id=client.id, requested_end=as_of,
            lead_events=events,
            current=LeadSessionPeriod(start_date=current_start, end_date=current_end, status=status),
            previous=LeadSessionPeriod(start_date=previous_start, end_date=previous_end, status=status),
        )

    exclusions = db.query(LeadExclusion).filter(LeadExclusion.client_id == client.id).all()
    mixed_exclusions = [rule for rule in exclusions if rule.event_name and
                        (rule.url_pattern or rule.session_source or rule.date_from or rule.date_to)]
    path_prefix = normalize_path_prefix(client.path_prefix)
    if latest:
        # Do not silently treat yesterday as settled. Anchor on a published watermark
        # and check one additional period for late or incomplete daily extracts.
        through = db.query(func.max(SyncJob.fact_watermark)).filter(
            SyncJob.client_id == client.id, SyncJob.source == "ga4",
            SyncJob.status.in_((SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL)),
            SyncJob.validation_status == ValidationStatus.PASSED,
        ).scalar()
        current_end = min(as_of, through or as_of)
    first = current_end - timedelta(days=(3 if latest else 2) * WINDOW_DAYS - 1)
    rows = _daily_traffic(db, client.id, first, current_end, client.timezone)
    for offset in range(WINDOW_DAYS + 1 if latest else 1):
        end = current_end - timedelta(days=offset)
        start = end - timedelta(days=WINDOW_DAYS - 1)
        candidate = _period(start, end, rows, events, property_id, path_prefix, mixed_exclusions, status)
        if offset == 0:
            first_status = candidate.status
        if offset == 0 or candidate.status == "measured":
            current = candidate
        if candidate.status in ("measured", "unsupported_exclusion"):
            break
    previous_end = current.start_date - timedelta(days=1)
    previous_start = previous_end - timedelta(days=WINDOW_DAYS - 1)
    return PilotLeadMeasurement(
        client_id=client.id, requested_end=as_of,
        fallback_reason=("unverified_coverage" if current_end < as_of else first_status) if current.end_date < as_of else None,
        lead_events=events,
        current=current,
        previous=_period(previous_start, previous_end, rows, events, property_id, path_prefix, mixed_exclusions, status),
    )
