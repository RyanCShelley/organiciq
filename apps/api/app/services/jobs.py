import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.job import SyncJob, SyncJobStatus
from app.schemas import SyncJobCreate

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = (
    SyncJobStatus.QUEUED,
    SyncJobStatus.FETCHING,
    SyncJobStatus.STAGING,
    SyncJobStatus.NORMALIZING,
    SyncJobStatus.VALIDATING,
)

# Statuses that mean a worker actually picked the job up.
RUNNING_JOB_STATUSES = (
    SyncJobStatus.FETCHING,
    SyncJobStatus.STAGING,
    SyncJobStatus.NORMALIZING,
    SyncJobStatus.VALIDATING,
)

# Serialize GA4 history remeasurements across workers, including legacy retries.
LEAD_REMEASURE_LOCK = 77548701
LEAD_REMEASURE_EXECUTION_LOCK = 77548702

# Audit pulls can be large; still fail jobs that clearly hung after a deploy/crash.
STALE_ACTIVE_JOB_MINUTES = 45

# A queued job has not run yet, so it must not be aged off the same clock: a
# full daily cycle (35 clients x 6 sources) legitimately sits in the queue for
# hours. This ceiling only catches a queue that never drained at all.
STALE_QUEUED_JOB_HOURS = 24


class OverlappingJobError(Exception):
    pass


def enqueue_sync_job(db: Session, client_id: UUID, payload: SyncJobCreate) -> SyncJob:
    if "workspace_remeasure" in (payload.params or {}):
        raise ValueError("Use the owner workspace to approve a GA4 history pull")
    if payload.end_date < payload.start_date:
        raise ValueError("end_date must be on or after start_date")

    job = SyncJob(
        client_id=client_id,
        source=payload.source,
        start_date=payload.start_date,
        end_date=payload.end_date,
        params_json=payload.params,
        status=SyncJobStatus.QUEUED,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise OverlappingJobError(
            f"An active sync job already exists for client={client_id} source={payload.source}"
        ) from exc
    db.refresh(job)
    return job


def list_sync_jobs(db: Session, client_id: UUID, limit: int = 50) -> list[SyncJob]:
    return (
        db.query(SyncJob)
        .filter(SyncJob.client_id == client_id)
        .order_by(SyncJob.created_at.desc())
        .limit(limit)
        .all()
    )


def list_active_jobs(db: Session, client_id: UUID | None = None) -> list[SyncJob]:
    query = db.query(SyncJob).filter(SyncJob.status.in_(ACTIVE_JOB_STATUSES))
    if client_id is not None:
        query = query.filter(SyncJob.client_id == client_id)
    return query.order_by(SyncJob.created_at.asc()).all()


def cancel_active_jobs(
    db: Session,
    client_id: UUID,
    *,
    message: str = "Cancelled by user",
) -> list[SyncJob]:
    jobs = list_active_jobs(db, client_id)
    now = datetime.now(timezone.utc)
    for job in jobs:
        job.status = SyncJobStatus.FAILED
        job.error_message = message
        job.completed_at = now
    if jobs:
        db.commit()
        for job in jobs:
            db.refresh(job)
    return jobs


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def fail_stale_active_jobs(
    db: Session,
    *,
    max_age_minutes: int = STALE_ACTIVE_JOB_MINUTES,
    max_queued_hours: int = STALE_QUEUED_JOB_HOURS,
) -> list[SyncJob]:
    """
    Mark hung jobs failed so Sync All / enqueue can proceed after worker crashes.

    Running and queued jobs are aged on separate clocks. Previously both used
    the 45-minute rule against created_at, which failed every queued job once a
    daily cycle took longer than 45 minutes to drain — at 35 clients that is
    most of the queue, silently, without ever having run.
    """
    now = datetime.now(timezone.utc)
    running_cutoff = now - timedelta(minutes=max_age_minutes)
    queued_cutoff = now - timedelta(hours=max_queued_hours)
    stale: list[SyncJob] = []

    running = (
        db.query(SyncJob)
        .filter(SyncJob.status.in_(RUNNING_JOB_STATUSES))
        .all()
    )
    for job in running:
        anchor = _as_utc(job.started_at) or _as_utc(job.updated_at) or _as_utc(job.created_at)
        cutoff = now - timedelta(minutes=max_age_minutes * 3 if job.source == "gsc_queries" else max_age_minutes)
        if anchor is None or anchor > cutoff:
            continue
        job.status = SyncJobStatus.FAILED
        job.error_message = (
            f"Timed out after {max_age_minutes} minutes while syncing (stuck job cleared)"
        )
        job.completed_at = now
        stale.append(job)

    queued = (
        db.query(SyncJob)
        .filter(SyncJob.status == SyncJobStatus.QUEUED)
        .filter(SyncJob.created_at < queued_cutoff)
        .all()
    )
    for job in queued:
        job.status = SyncJobStatus.FAILED
        job.error_message = (
            f"Never started — still queued after {max_queued_hours}h "
            "(worker backlog or worker not running)"
        )
        job.completed_at = now
        stale.append(job)

    if stale:
        db.commit()
        for job in stale:
            db.refresh(job)
    return stale


#: Jobs that do not need to wait behind another provider's pull, each on its own lane. The worker runs one job at a
#: time per lane, in the order queued, and the lanes run side by side. Each external API (Google Analytics, Search
#: Console pages, Search Console queries, Bing, Google Ads, SE Ranking, AI platforms, site crawl) talks to an independent
#: endpoint/table set, so running them concurrently cuts initial client pull time from sum-of-all to slowest-single.
LANES: dict[str, frozenset[str]] = {
    "llm": frozenset({"llm_visibility"}),
    "crawl": frozenset({"site_crawl"}),
    "ga4": frozenset({"ga4"}),
    "gsc_pages": frozenset({"gsc_pages"}),
    "gsc_queries": frozenset({"gsc_queries"}),
    "bing": frozenset({"bing_query_stats"}),
    "ads": frozenset({"google_ads"}),
    "seranking": frozenset({
        "se_ranking_search",
        "se_ranking_ai",
        "se_ranking_audit",
        "se_ranking_domain_keywords",
        "se_ranking_backlinks",
        "se_ranking_ai_search",
    }),
}


def lane_of(source: str) -> str:
    for name, sources in LANES.items():
        if source in sources:
            return name
    return "main"


def claim_next_job(db: Session, lane: str = "main") -> SyncJob | None:
    query = db.query(SyncJob).filter(SyncJob.status == SyncJobStatus.QUEUED)
    if lane == "main":
        query = query.filter(SyncJob.source.notin_([src for sources in LANES.values() for src in sources]))
    else:
        query = query.filter(SyncJob.source.in_(LANES[lane]))
    if lane == "ga4":
        db.execute(func.pg_advisory_xact_lock(LEAD_REMEASURE_LOCK))
        remeasure = SyncJob.params_json["lead_remeasure"].astext == "true"
        running_remeasure = db.query(SyncJob.id).filter(
            SyncJob.source == "ga4", SyncJob.status.in_(RUNNING_JOB_STATUSES), remeasure,
        ).first()
        if running_remeasure or not db.scalar(func.pg_try_advisory_xact_lock(LEAD_REMEASURE_EXECUTION_LOCK)):
            query = query.filter(remeasure.is_not(True))
    job = (
        query.order_by(SyncJob.created_at.asc())
        .with_for_update(skip_locked=True)
        .first()
    )
    if job is None:
        if lane == "ga4":
            db.rollback()
        return None

    job.status = SyncJobStatus.FETCHING
    job.started_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(job)
    return job


def mark_job_failed(db: Session, job: SyncJob, message: str) -> SyncJob:
    job.status = SyncJobStatus.FAILED
    job.error_message = message
    job.completed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(job)
    return job


def _job_handlers() -> dict[str, object]:
    from app.ingestion.crawler.pipeline import run_site_crawl_job
    from app.ingestion.ga4.pipeline import run_ga4_job
    from app.ingestion.gsc.pipeline import run_gsc_pages_job, run_gsc_queries_job
    from app.ingestion.seranking.pipeline import run_seranking_search_job
    from app.ingestion.seranking.pipeline_ai import run_seranking_ai_job
    from app.ingestion.seranking.pipeline_audit import run_seranking_audit_job
    from app.ingestion.seranking.pipeline_ai_search import run_seranking_ai_search_job
    from app.ingestion.seranking.pipeline_backlinks import run_seranking_backlinks_job
    from app.ingestion.dataforseo.keyword_metrics import (
        run_dataforseo_keyword_metrics_job,
    )
    from app.ingestion.dataforseo.competitor_keywords import (
        run_dataforseo_competitor_keywords_job,
    )
    from app.ingestion.seranking.pipeline_domain import run_seranking_domain_keywords_job
    from app.llm_visibility.runner import run_llm_visibility_job
    from app.services.ads_pull import run_google_ads_job
    from app.services.bing_sync import run_bing_query_stats_job

    return {
        "gsc_pages": run_gsc_pages_job,
        "gsc_queries": run_gsc_queries_job,
        "ga4": run_ga4_job,
        "se_ranking_search": run_seranking_search_job,
        "se_ranking_ai": run_seranking_ai_job,
        "se_ranking_audit": run_seranking_audit_job,
        # On-demand only — 100 SE Ranking credits per run, so it is deliberately
        # absent from daily_sync._PROVIDER_SOURCES.
        "se_ranking_domain_keywords": run_seranking_domain_keywords_job,
        # DataForSEO keyword overview, billed per keyword looked up, so
        # on-demand like its neighbours.
        "dataforseo_keyword_metrics": run_dataforseo_keyword_metrics_job,
        # DataForSEO Labs, billed per request and row: three competitors a client
        # at most, bought at most monthly by
        # daily_sync.enqueue_due_competitor_keywords.
        "dataforseo_competitor_keywords": run_dataforseo_competitor_keywords_job,
        # The two above were queued under these names until they moved to
        # DataForSEO. A job already waiting when that deployed still has one.
        "se_ranking_keyword_metrics": run_dataforseo_keyword_metrics_job,
        "se_ranking_competitor_keywords": run_dataforseo_competitor_keywords_job,
        # Per-URL backlink counts. Not in daily_sync: a link profile moves
        # slowly, and it is read monthly alongside the crawl.
        "se_ranking_backlinks": run_seranking_backlinks_job,
        # On-demand only, and the most expensive source by far: 200 credits per
        # returned prompt. Never in daily_sync._PROVIDER_SOURCES.
        "se_ranking_ai_search": run_seranking_ai_search_job,
        # First-party crawl. Runs monthly rather than daily, and writes under
        # its own crawl source so it can be compared against the SE Ranking
        # audit before anything reads it.
        "site_crawl": run_site_crawl_job,
        # Bing's query statistics are weekly; scheduled by daily_sync.enqueue_due_bing_syncs.
        "bing_query_stats": run_bing_query_stats_job,
        # Google Ads for a client on Ads Accelerator, every account it has; queued daily by ads_pull.maybe_pull_ads and by Pull data.
        "google_ads": run_google_ads_job,
        # Asks the AI platforms the watchlist's paired prompts; monthly, by daily_sync.enqueue_due_llm_runs.
        "llm_visibility": run_llm_visibility_job,
    }


class JobStopped(Exception):
    """A person asked for this job to stop. Raised from inside a long loop; the job's own failure handling records it."""


_running = threading.local()
_STOP_CHECK_EVERY_SECONDS = 2.0


def _process_job(db: Session, job: SyncJob) -> SyncJob:
    params = job.params_json or {}
    if job.source == "ga4":
        if params.get("workspace_remeasure"):
            from app.services.workspace_remeasure import approved_scope_matches

            if not approved_scope_matches(db, job):
                return mark_job_failed(db, job, "The approved GA4 property, lead events or dates changed")
        elif params.get("lead_remeasure"):
            from app.services.lead_remeasure import requires_workspace_approval

            if requires_workspace_approval(db, job.client_id):
                return mark_job_failed(db, job, "This client requires a dated workspace approval for its GA4 history pull")
    handler = _job_handlers().get(job.source)
    if handler is None:
        return mark_job_failed(db, job, f"Unknown source: {job.source}")
    _running.job_id, _running.checked_at = job.id, 0.0
    try:
        return handler(db, job)  # type: ignore[operator]
    finally:
        _running.job_id = None


def process_job(db: Session, job: SyncJob) -> SyncJob:
    if job.source != "ga4" or not (job.params_json or {}).get("lead_remeasure"):
        return _process_job(db, job)

    # A stale-job cleanup can mark a slow pull failed before its worker exits.
    # Keep a separate transaction open for the execution lock across job commits.
    result = None
    try:
        with db.get_bind().begin() as lease:
            if not lease.scalar(func.pg_try_advisory_xact_lock(LEAD_REMEASURE_EXECUTION_LOCK)):
                job.status = SyncJobStatus.QUEUED
                job.started_at = None
                db.commit()
                return job
            result = _process_job(db, job)
    except SQLAlchemyError:
        if result is None:
            raise
        # The job session already committed its result. Failure on the separate
        # advisory-lock connection during teardown cannot change that outcome.
        logger.warning("Could not close the GA4 history execution lease", exc_info=True)
    return result


def check_stop() -> None:
    """Called at the top of each page, batch or call in a long job: stop if a person asked. A job that is saving rows to
    the database is not interrupted until the save ends; the next check is the first chance after it.

    Reads the job's flag in its own short session, at most once every couple of seconds, so it costs next to nothing.
    """
    job_id = getattr(_running, "job_id", None)
    if job_id is None:
        return
    now = time.monotonic()
    if now - getattr(_running, "checked_at", 0.0) < _STOP_CHECK_EVERY_SECONDS:
        return
    _running.checked_at = now
    from app.core.db import SessionLocal

    with SessionLocal() as session:
        params = session.query(SyncJob.params_json).filter(SyncJob.id == job_id).scalar()
    who = (params or {}).get("stop_requested_by")
    if who:
        raise JobStopped(f"Stopped by {who}")


