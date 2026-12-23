"""Drop staging rows once they have been published to facts.

Staging tables hold the raw API payload for one job. Each fetch clears rows for
its *own* job id, but job ids are unique, so nothing ever removed a previous
run's rows — every staging table grew without bound while only ever being read
once, immediately after the fetch that wrote it.

`staging_gsc_query_pages` dominates: its grain is date x query x page x country
x device and every row also carries the full JSON response in `raw`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.crawl import StagingSerAuditIssue, StagingSerAuditPage
from app.models.ga4 import StagingGa4Event, StagingGa4Traffic
from app.models.gsc import StagingGscDaily, StagingGscPage, StagingGscQueryPage
from app.models.job import SyncJob, SyncJobStatus
from app.models.seranking import (
    StagingSerAiCheck,
    StagingSerAiPresence,
    StagingSerAiPrompt,
    StagingSerAiTrackerStats,
    StagingSerCompetitor,
    StagingSerKeyword,
    StagingSerPosition,
    StagingSerSiteSummary,
)

logger = logging.getLogger("organiciq.staging")

# Every staging model, keyed by the job source that writes it. A job only ever
# populates its own tables, so a wrong entry costs nothing but a no-op delete.
_STAGING_BY_SOURCE: dict[str, tuple[type, ...]] = {
    "gsc_pages": (StagingGscPage, StagingGscDaily),
    "gsc_queries": (StagingGscQueryPage,),
    "ga4": (StagingGa4Traffic, StagingGa4Event),
    "se_ranking_search": (
        StagingSerKeyword,
        StagingSerPosition,
        StagingSerCompetitor,
        StagingSerSiteSummary,
    ),
    "se_ranking_ai": (
        StagingSerAiPrompt,
        StagingSerAiCheck,
        StagingSerAiPresence,
        StagingSerAiTrackerStats,
    ),
    "se_ranking_audit": (StagingSerAuditPage, StagingSerAuditIssue),
    # Writes straight to facts; one page, nothing staged.
    "se_ranking_domain_keywords": (),
    "se_ranking_ai_search": (),
    # The crawler holds its pages in memory for the run and writes facts
    # directly; there is no staging table to purge.
    "site_crawl": (),
    # One request, upserted straight into facts; no staging tables to purge.
    "bing_query_stats": (),
    # Google Ads rows go straight into the ads tables; nothing is staged.
    "google_ads": (),
    # Responses are written straight to llm_responses; nothing staged.
    "llm_visibility": (),
    # One request, merged in memory, upserted into facts.
    "se_ranking_backlinks": (),
    # Writes straight to facts; no staging tables to purge.
    "dataforseo_keyword_metrics": (),
    # Writes straight to facts; no staging tables to purge.
    "dataforseo_competitor_keywords": (),
    # Their old names, for a job queued before the rename.
    "se_ranking_keyword_metrics": (),
    "se_ranking_competitor_keywords": (),
}


def purge_staging_for_job(db: Session, *, job_id: UUID, source: str) -> int:
    """
    Delete this job's staging rows. Returns rows removed.

    Called after a successful publish. Never raises: losing the cleanup is a
    storage problem, but failing the job here would discard a good sync.
    """
    models = _STAGING_BY_SOURCE.get(source)
    if not models:
        return 0

    removed = 0
    try:
        for model in models:
            removed += (
                db.query(model)
                .filter(model.job_id == job_id)
                .delete(synchronize_session=False)
            )
        db.commit()
    except Exception:  # noqa: BLE001 — cleanup must not fail a successful job
        db.rollback()
        logger.exception("Staging purge failed for job=%s source=%s", job_id, source)
        return 0
    return removed


#: How long a finished job's staging rows are left alone. A cancelled job is marked failed while the worker may still be
#: saving from its rows; a day is far past any job's time limit.
SWEEP_AFTER = timedelta(days=1)


def purge_finished_staging(db: Session, now: datetime | None = None) -> int:
    """Delete staging rows whose job ended at least a day ago, and return how many went.

    A job only clears its own rows when it succeeds, so every failed, cancelled or interrupted pull left its rows behind
    for good: 1.5 million of them by December 2026.
    """
    cutoff = (now or datetime.now(timezone.utc)) - SWEEP_AFTER
    finished = db.query(SyncJob.id).filter(
        SyncJob.status.in_((SyncJobStatus.SUCCESSFUL, SyncJobStatus.PARTIAL, SyncJobStatus.FAILED)), SyncJob.completed_at < cutoff
    )
    removed = 0
    for model in sorted({m for models in _STAGING_BY_SOURCE.values() for m in models}, key=lambda m: m.__tablename__):
        removed += db.query(model).filter(model.job_id.in_(finished)).delete(synchronize_session=False)
        db.commit()
    if removed:
        logger.info("Staging sweep removed %d rows left by finished jobs", removed)
    return removed
