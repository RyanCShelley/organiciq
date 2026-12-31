"""Preview and approve the exact GA4 lead history pull from the owner workspace."""

from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
import jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.settings import get_settings
from app.core.urls import normalize_path_prefix
from app.models.client import Client
from app.models.config import LeadExclusion
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.services import lead_conversions, lead_remeasure
from app.services.jobs import ACTIVE_JOB_STATUSES

APPROVAL_AUDIENCE = "workspace-lead-remeasure"
APPROVAL_PARAM = "workspace_remeasure"


def current_events(db: Session, client: Client) -> list[str]:
    return sorted(lead_conversions.counted_events(db, client))


def _scope(db: Session, client: Client, *, lock_connection: bool = False) -> dict:
    property_query = db.query(Integration.external_property_id).filter_by(
        client_id=client.id, provider=IntegrationProvider.GA4, connection_status=ConnectionStatus.CONNECTED,
    )
    if lock_connection:
        property_query = property_query.with_for_update()
    property_id = property_query.scalar()
    return dict(property=property_id, domain=client.domain, timezone=client.timezone,
                path_prefix=normalize_path_prefix(client.path_prefix))


def _latest_workspace_job(db: Session, client_id) -> SyncJob | None:
    return (db.query(SyncJob)
            .filter(SyncJob.client_id == client_id, SyncJob.source == lead_remeasure.SOURCE,
                    SyncJob.params_json.has_key(APPROVAL_PARAM))
            .order_by(SyncJob.created_at.desc(), SyncJob.id.desc()).first())


def history_unverified(db: Session, client: Client) -> bool:
    """Keep leads hidden until the approved history pull is complete and settings still match."""
    job = _latest_workspace_job(db, client.id)
    if job is None:
        return False
    extract = (job.params_json or {}).get("ga4_extract") or {}
    return (
        job.status != SyncJobStatus.SUCCESSFUL or job.validation_status != ValidationStatus.PASSED
        or job.fact_watermark is None or job.fact_watermark < job.end_date
        or extract.get("lead_sessions_verified") is not True
        or not approved_scope_matches(db, job)
    )


def _plan(db: Session, client: Client, events: list[str]) -> tuple[dict, dict]:
    if len(events) > 100 or any(not event.strip() or len(event.strip()) > 255 for event in events):
        raise HTTPException(422, "Use up to 100 nonempty GA4 event names of at most 255 characters each")
    wanted = sorted(set(event.strip() for event in events))
    exclusions = {rule.event_name for rule in db.query(LeadExclusion).filter_by(client_id=client.id)
                  if rule.event_name and not (rule.date_from or rule.date_to or rule.session_source or rule.url_pattern)}
    restricted = exclusions | lead_conversions.engagement_events(db, client.id)
    if restricted.intersection(wanted):
        raise HTTPException(422, "Excluded or engagement events cannot be selected as leads")

    current = current_events(db, client)
    measured = lead_remeasure.events_to_measure(db, client)
    latest = _latest_workspace_job(db, client.id)
    # Old facts have no verified session evidence. An explicit preview can also
    # recover those clients without making them change their real lead events.
    retry = latest is None or history_unverified(db, client)
    span = lead_remeasure.window(db, client.id) if wanted != measured or retry else None
    start, end = (day.isoformat() for day in span) if span else (None, None)
    scope = _scope(db, client)
    busy = db.query(SyncJob.id).filter(SyncJob.client_id == client.id, SyncJob.source == lead_remeasure.SOURCE,
                                      SyncJob.status.in_(ACTIVE_JOB_STATUSES)).first()
    reason = None
    if busy and (wanted != current or span):
        reason = "Wait for this client's active GA4 pull to finish and preview the dates again"
    elif span and not scope["property"]:
        reason = "Confirm the connected GA4 property before approving a history pull"
    state = dict(client=str(client.id), events=wanted, start=start, end=end,
                 current=current, measured=measured, **scope, reason=reason)
    state["retry_job"] = str(latest.id) if latest is not None else None
    result = dict(events=wanted, start=start, end=end, needs_approval=span is not None, reason=reason)
    return state, result


def preview(db: Session, client: Client, events: list[str]) -> dict:
    state, result = _plan(db, client, events)
    expires = datetime.now(timezone.utc) + timedelta(minutes=15)
    token = jwt.encode(dict(state=state, exp=expires, aud=APPROVAL_AUDIENCE),
                       get_settings().auth_secret, algorithm="HS256")
    return {**result, "token": token}


def confirm(db: Session, client: Client, events: list[str], token: str) -> dict:
    try:
        approved = jwt.decode(token, get_settings().auth_secret, algorithms=["HS256"],
                              audience=APPROVAL_AUDIENCE, options={"require": ["exp", "aud", "state"]})["state"]
    except jwt.PyJWTError as exc:
        raise HTTPException(409, "Preview the latest lead events and dates before confirming") from exc

    client_id = client.id
    locked_client = db.query(Client).filter_by(id=client_id).populate_existing().with_for_update().one()
    state, result = _plan(db, locked_client, events)
    if approved != state:
        db.rollback()
        raise HTTPException(409, "The lead events, GA4 connection or dates changed. Review them again")
    if result["reason"]:
        db.rollback()
        raise HTTPException(409, result["reason"])
    try:
        if state["current"] != state["events"]:
            lead_conversions.sync(db, locked_client.id, state["events"])
            if current_events(db, locked_client) != state["events"]:
                raise HTTPException(422, "Some selected event types are incompatible with this client")
        job = None
        if result["needs_approval"]:
            proof = {key: state[key] for key in ("events", "property", "domain", "path_prefix", "timezone",
                                                "start", "end")}
            job = SyncJob(
                client_id=locked_client.id, source=lead_remeasure.SOURCE,
                start_date=date.fromisoformat(state["start"]), end_date=date.fromisoformat(state["end"]),
                status=SyncJobStatus.QUEUED,
                params_json={lead_remeasure.FLAG: True, APPROVAL_PARAM: proof,
                             "reason": "Lead history pull approved in the owner workspace"},
            )
            db.add(job)
            db.flush()
        job_id = str(job.id) if job is not None else None
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A GA4 pull started while you approved the change. Preview again") from exc
    except HTTPException:
        db.rollback()
        raise
    return {**result, "token": None, "job_id": job_id, "changed": state["current"] != state["events"]}


def approved_scope_matches(db: Session, job: SyncJob, *, lock_connection: bool = False) -> bool:
    approved = (job.params_json or {}).get(APPROVAL_PARAM)
    if approved is None:
        return True
    client = db.get(Client, job.client_id, populate_existing=True)
    return client is not None and approved == dict(
        **_scope(db, client, lock_connection=lock_connection), events=lead_remeasure.events_to_measure(db, client),
        start=job.start_date.isoformat(), end=job.end_date.isoformat(),
    )


def protect_legacy_change(db: Session, client: Client, before: list[str]) -> None:
    """Run before committing legacy settings. Activated accounts require the dated preview."""
    if not lead_remeasure.requires_workspace_approval(db, client.id):
        return
    db.flush()
    if sorted(before) != sorted(lead_remeasure.events_to_measure(db, client)):
        db.rollback()
        raise HTTPException(409, "Review lead events and the exact history dates in the owner workspace.")
