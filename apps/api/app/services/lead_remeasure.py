"""Re-pull a client's GA4 history when the events that count as a lead change.

Visits with a lead are measured by GA4 when the history is pulled, with the lead events of the
day (ingestion/ga4/fetch.lead_events_to_measure). Change those events, or a test-lead rule that
removes an event outright, and every stored row was measured against the old list. So the change
queues a GA4 re-pull of the stored history, and until it finishes every lead rate in the app
reads "remeasuring" instead of the old number.

Rules on a page, a source or dates need no re-pull: they are applied when rates are read
(services/lead_rate), so they take effect at once.

Stored data only changes through the queued sync job, never inside the request that made the change.

What counts as remeasuring, read from sync jobs alone (no extra state to drift):
- a GA4 job marked `lead_remeasure` is queued or running;
- or the newest GA4 pull measured different lead events than the client has now (a change landed
  while another GA4 pull was running; the worker queues the re-pull when that pull ends);
- or the newest remeasure failed. The daily cycle queues the re-pull in place of its own GA4 window
  then, so a failed re-pull is tried again once a day.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.backfill import backfill_window
from app.models.ga4 import FactGa4Traffic
from app.models.job import SyncJob, SyncJobStatus
from app.schemas import SyncJobCreate
from app.services.jobs import ACTIVE_JOB_STATUSES, OverlappingJobError, enqueue_sync_job

logger = logging.getLogger(__name__)

SOURCE = "ga4"
FLAG = "lead_remeasure"
REASON = (
    "Lead rate is being remeasured with the new lead events; it will be back when the GA4 re-pull finishes."
)  # lead_rate.REMEASURING says the same; kept here so this module needs nothing from lead_rate
#: Baselines read 24 months; one more covers the month in progress. A longer pull risks the
#: worker's 45-minute limit on a running job, and older rows feed nothing that shows a rate.
MAX_MONTHS = 25


def events_to_measure(db: Session, client) -> list[str]:
    from app.ingestion.ga4.fetch import lead_events_to_measure

    return lead_events_to_measure(db, client)


def window(db: Session, client_id, today: date | None = None) -> tuple[date, date] | None:
    """The stored GA4 history, capped at MAX_MONTHS. None when nothing is stored: nothing to remeasure."""
    earliest = (
        db.query(FactGa4Traffic.date)
        .filter(FactGa4Traffic.client_id == client_id)
        .order_by(FactGa4Traffic.date.asc())
        .limit(1)
        .scalar()
    )
    if earliest is None:
        return None
    start, end = backfill_window(SOURCE, MAX_MONTHS, today)
    start = max(start, earliest)
    return (start, end) if start <= end else None


def _params(reason: str) -> dict[str, Any]:
    return {FLAG: True, "reason": reason, "requested_at": datetime.now(timezone.utc).isoformat()}


def requires_workspace_approval(db: Session, client_id) -> bool:
    from app.models.workspace import WorkspaceClient

    return db.query(WorkspaceClient.client_id).filter_by(client_id=client_id).first() is not None


def queue(db: Session, client, reason: str) -> dict[str, Any]:
    """Queue the re-pull. Call after the change is committed. Returns what happened, for the response.

    If a GA4 pull is already queued, it is widened to the history and marked instead (it has not
    started, so it will measure with the new events). If one is running, the worker queues the
    re-pull when it ends (see after_job).
    """
    if requires_workspace_approval(db, client.id):
        return {"status": "approval_required"}
    span = window(db, client.id)
    if span is None:
        return {"status": "nothing_stored"}
    start, end = span
    try:
        job = enqueue_sync_job(db, client.id, SyncJobCreate(source=SOURCE, start_date=start, end_date=end, params=_params(reason)))
        return {"status": "queued", "job_id": str(job.id), "start": start.isoformat(), "end": end.isoformat()}
    except OverlappingJobError:
        pass
    active = (
        db.query(SyncJob)
        .filter(SyncJob.client_id == client.id, SyncJob.source == SOURCE, SyncJob.status.in_(ACTIVE_JOB_STATUSES))
        .with_for_update()
        .first()
    )
    if active is not None and active.status == SyncJobStatus.QUEUED:
        if (active.params_json or {}).get("workspace_remeasure"):
            db.rollback()
            return {"status": "approval_required"}
        active.start_date = min(active.start_date, start)
        active.end_date = max(active.end_date, end)
        active.params_json = {**(active.params_json or {}), **_params(reason)}
        db.commit()
        return {"status": "queued", "job_id": str(active.id), "start": active.start_date.isoformat(),
            "end": active.end_date.isoformat()}
    db.rollback()
    # Running: its params belong to the worker now, so nothing is written to it. When it ends,
    # its manifest shows the old events and after_job queues the re-pull.
    return {"status": "after_running_pull"}


def _newest_with_manifest(db: Session, client_id) -> SyncJob | None:
    return (
        db.query(SyncJob)
        .filter(
            SyncJob.client_id == client_id,
            SyncJob.source == SOURCE,
            SyncJob.params_json["ga4_extract"].has_key("lead_events"),  # noqa: W601 — JSONB ? operator
        )
        .order_by(SyncJob.created_at.desc())
        .first()
    )


def _measured_other_events(db: Session, client) -> bool:
    job = _newest_with_manifest(db, client.id)
    if job is None:
        return False
    measured = sorted((job.params_json or {}).get("ga4_extract", {}).get("lead_events") or [])
    return measured != events_to_measure(db, client)


def _newest_remeasure(db: Session, client_id) -> SyncJob | None:
    return (
        db.query(SyncJob)
        .filter(SyncJob.client_id == client_id, SyncJob.source == SOURCE, SyncJob.params_json[FLAG].astext == "true")
        .order_by(SyncJob.created_at.desc())
        .first()
    )


def _newest_remeasure_failed(db: Session, client_id) -> bool:
    job = _newest_remeasure(db, client_id)
    return job is not None and job.status == SyncJobStatus.FAILED


def in_progress(db: Session, client) -> bool:
    """True while this client's lead rates are waiting on a re-pull: show REASON, not a number."""
    from app.models.client import Client

    if not isinstance(client, Client):
        client = db.get(Client, client)
        if client is None:
            return False
    active = (
        db.query(SyncJob.id)
        .filter(
            SyncJob.client_id == client.id,
            SyncJob.source == SOURCE,
            SyncJob.status.in_(ACTIVE_JOB_STATUSES),
            SyncJob.params_json[FLAG].astext == "true",
        )
        .first()
    )
    if active is not None:
        return True
    return _measured_other_events(db, client) or _newest_remeasure_failed(db, client.id)


def after_job(db: Session, job_id) -> dict[str, Any] | None:
    """Worker hook after a GA4 pull ends: if it measured events the client no longer uses, the
    lead events changed while it ran, so queue the re-pull now. A failed remeasure is not retried
    here (it would loop); the daily cycle retries it."""
    from app.models.client import Client

    job = db.get(SyncJob, job_id)
    if job is None or job.source != SOURCE or job.status in ACTIVE_JOB_STATUSES:
        return None
    if (job.params_json or {}).get("workspace_remeasure"):
        return None
    manifest = (job.params_json or {}).get("ga4_extract") or {}
    if "lead_events" not in manifest:
        return None
    client = db.get(Client, job.client_id)
    if client is None or sorted(manifest.get("lead_events") or []) == events_to_measure(db, client):
        return None
    return queue(db, client, "Lead events changed while a GA4 pull was running")


def due(db: Session, client) -> bool:
    """For the daily cycle: queue the re-pull instead of the daily window when the last one failed.

    Only a failed remeasure is retried here. A mismatch between stored and current events is not, on
    purpose: right after a deploy that could start full-history re-pulls for clients whose events changed
    before this existed, and history re-pulls for other clients wait for a go-ahead. A mismatch from a
    change during a running pull is queued by after_job when that pull ends."""
    if requires_workspace_approval(db, client.id):
        return False
    job = _newest_remeasure(db, client.id)
    return (job is not None and job.status == SyncJobStatus.FAILED
            and not (job.params_json or {}).get("workspace_remeasure"))


def queue_if_changed(db: Session, client, before: list[str], reason: str) -> dict[str, Any] | None:
    """Queue the re-pull when the events GA4 measures differ from `before`. Call after commit."""
    if sorted(before) == events_to_measure(db, client):
        return None
    try:
        return queue(db, client, reason)
    except Exception:  # noqa: BLE001 — the change itself is saved; the daily cycle and status still show it
        db.rollback()
        logger.exception("Could not queue the lead remeasure for client %s", client.id)
        return {"status": "not_queued"}
