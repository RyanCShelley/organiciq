"""Read the Organic IQ pilot's 28-day lead-session measurements from stored GA4 facts."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select, true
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
    non_paid: LeadSessionMetrics | None = None
    organic_search: LeadSessionMetrics | None = None
    ai_referral: LeadSessionMetrics | None = None
    paid: LeadSessionMetrics | None = None


class PilotLeadMeasurement(BaseModel):
    client_id: UUID
    source: Literal["ga4"] = "ga4"
    lead_events: list[str]
    current: LeadSessionPeriod
    previous: LeadSessionPeriod


def _daily_traffic(db: Session, client_id: UUID, start: date, end: date):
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
    manifest = SyncJob.params_json["ga4_extract"]
    # Read the facts and their most recent possible publisher in the same DB snapshot.
    # An unverified newer publish may have left older fact rows behind.
    job = (
        select(
            SyncJob.start_date, SyncJob.end_date, SyncJob.fact_watermark,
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
            daily.c.day.between(SyncJob.start_date, SyncJob.end_date),
            (
                SyncJob.status.in_((SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL,
                                   SyncJobStatus.NORMALIZING, SyncJobStatus.VALIDATING))
                | ((SyncJob.status == SyncJobStatus.FAILED) & SyncJob.params_json.has_key("ga4_extract"))  # noqa: W601
            ),
        )
        .order_by(func.coalesce(SyncJob.started_at, SyncJob.created_at).desc(), SyncJob.id.desc())
        .limit(1)
        .correlate(daily)
        .lateral()
    )
    return db.query(daily, job).select_from(daily).outerjoin(job, true()).all()


def _verified(row, events: list[str], property_id: str, path_prefix: str | None) -> bool:
    return (
        row.job_status in (SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL)
        and row.validation_status == ValidationStatus.PASSED
        and row.fact_watermark is not None
        and row.day <= row.fact_watermark
        and row.complete is True
        and row.lead_sessions_verified is True
        and row.manifest_start == row.start_date.isoformat()
        and row.manifest_end == row.end_date.isoformat()
        and row.property_id == property_id
        and row.lead_events == events
        and row.path_prefix == path_prefix
    )


def _metrics(rows) -> LeadSessionMetrics:
    sessions = int(sum(row.sessions for row in rows))
    leads = int(sum(row.leads for row in rows))
    return LeadSessionMetrics(sessions=sessions, lead_sessions=leads, lead_rate_pct=lead_rate.rate_pct(leads, sessions))


def _period(start: date, end: date, rows, events: list[str], property_id: str, path_prefix: str | None,
            mixed_exclusions: list[LeadExclusion]) -> LeadSessionPeriod:
    period = {"start_date": start, "end_date": end}
    if any((rule.date_from is None or rule.date_from <= end) and (rule.date_to is None or rule.date_to >= start)
           for rule in mixed_exclusions):
        return LeadSessionPeriod(**period, status="unsupported_exclusion")
    rows = [row for row in rows if start <= row.day <= end]
    if len({row.day for row in rows}) != WINDOW_DAYS:
        return LeadSessionPeriod(**period, status="missing_traffic_days")
    if not all(_verified(row, events, property_id, path_prefix) for row in rows):
        return LeadSessionPeriod(**period, status="unverified_coverage")
    if any(row.unmeasured for row in rows):
        return LeadSessionPeriod(**period, status="unmeasured_lead_sessions")
    return LeadSessionPeriod(
        **period,
        status="measured",
        non_paid=_metrics([row for row in rows if row.channel not in PAID_CHANNELS]),
        organic_search=_metrics([row for row in rows if row.channel == OrganicChannel.ORGANIC_SEARCH]),
        ai_referral=_metrics([row for row in rows if row.channel == OrganicChannel.AI_REFERRAL]),
        paid=_metrics([row for row in rows if row.channel in PAID_CHANNELS]),
    )


def measure_pilot_leads(db: Session, client: Client, *, as_of: date) -> PilotLeadMeasurement:
    current_end = as_of
    current_start = current_end - timedelta(days=WINDOW_DAYS - 1)
    previous_end = current_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=WINDOW_DAYS - 1)
    events = lead_remeasure.events_to_measure(db, client) if client.business_model == "lead_gen" else []

    status: MeasurementStatus | None = None
    property_id = None
    if client.business_model != "lead_gen":
        status = "unsupported_business_model"
    elif {"purchase", "in_app_purchase", "ecommerce_purchase"}.intersection(events):
        status = "unsupported_purchase_event"
    elif not events:
        status = "no_lead_events"
    elif lead_remeasure.in_progress(db, client):
        status = "remeasuring"
    else:
        property_id = db.query(Integration.external_property_id).filter(
            Integration.client_id == client.id, Integration.provider == IntegrationProvider.GA4,
            Integration.connection_status == ConnectionStatus.CONNECTED,
        ).scalar()

    if status is not None or not property_id:
        status = status or "unverified_coverage"
        return PilotLeadMeasurement(
            client_id=client.id,
            lead_events=events,
            current=LeadSessionPeriod(start_date=current_start, end_date=current_end, status=status),
            previous=LeadSessionPeriod(start_date=previous_start, end_date=previous_end, status=status),
        )

    exclusions = db.query(LeadExclusion).filter(LeadExclusion.client_id == client.id).all()
    mixed_exclusions = [rule for rule in exclusions if rule.event_name and
                        (rule.url_pattern or rule.session_source or rule.date_from or rule.date_to)]
    rows = _daily_traffic(db, client.id, previous_start, current_end)
    path_prefix = normalize_path_prefix(client.path_prefix)
    return PilotLeadMeasurement(
        client_id=client.id,
        lead_events=events,
        current=_period(current_start, current_end, rows, events, property_id, path_prefix, mixed_exclusions),
        previous=_period(previous_start, previous_end, rows, events, property_id, path_prefix, mixed_exclusions),
    )
