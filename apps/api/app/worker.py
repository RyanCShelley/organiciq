import ctypes
import gc
import importlib
import logging
import threading
import time

from app.core.db import SessionLocal
from app.core.settings import get_settings
from app.models.job import SyncJob

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("organiciq.worker")


def _jobs_module():
    """
    Return the job dispatch module.

    In development each cycle hot-reloads ingestion code so edits land without a
    worker restart. That must never run in production: reloading modules that
    define SQLAlchemy models and enums re-creates those classes mid-process,
    which breaks identity checks and mapper registration in ways that surface as
    sporadic job failures — and it burns CPU on every poll.
    """
    import sys

    from app.services import jobs

    if get_settings().is_production:
        return jobs

    importlib.reload(jobs)
    for module_name in (
        "app.ingestion.google_auth",
        "app.ingestion.google_credentials",
        "app.ingestion.gsc.fetch",
        "app.ingestion.gsc.publish",
        "app.ingestion.gsc.pipeline",
        "app.ingestion.ga4.fetch",
        "app.ingestion.ga4.pipeline",
        "app.ingestion.seranking.client",
        "app.ingestion.seranking.audit_pages",
        "app.ingestion.seranking.fetch_audit",
        "app.ingestion.seranking.publish_audit",
        "app.ingestion.seranking.pipeline_audit",
    ):
        module = sys.modules.get(module_name)
        if module is None:
            continue
        try:
            importlib.reload(module)
        except Exception:
            logger.exception("Hot reload failed for %s; restart worker after model changes", module_name)
    return jobs


def run_once(lane: str = "main") -> bool:
    jobs = _jobs_module()
    db = SessionLocal()
    try:
        stale = jobs.fail_stale_active_jobs(db) if lane == "main" else []
        for job in stale:
            logger.warning(
                "Cleared stale job %s source=%s client=%s",
                job.id,
                job.source,
                job.client_id,
            )
        job = jobs.claim_next_job(db, lane)
        if job is None:
            return False
        job_id = job.id
        logger.info("Processing job %s source=%s client=%s", job_id, job.source, job.client_id)
        try:
            result = jobs.process_job(db, job)
            # Counts and watermark, not just the status: a job that succeeds
            # having written nothing looks identical to a healthy one otherwise,
            # which is exactly the case that is hard to diagnose after the fact.
            logger.info(
                "Job %s finished status=%s fetched=%s written=%s through=%s%s",
                job_id,
                result.status.value,
                result.records_fetched,
                result.records_written,
                result.fact_watermark,
                f" note={result.error_message}" if result.error_message else "",
            )
            if result.status.value in {"successful", "partial"} and not result.records_written:
                logger.warning(
                    "Job %s (%s) succeeded but wrote no rows for client %s",
                    job_id,
                    result.source,
                    result.client_id,
                )
        except Exception as exc:  # noqa: BLE001 — worker must not crash on one bad job
            db.rollback()
            logger.exception("Job %s failed with unhandled exception", job_id)
            job = db.get(SyncJob, job_id)
            if job is not None:
                jobs.mark_job_failed(db, job, f"Unhandled worker error: {type(exc).__name__}: {str(exc)[:300]}")
        _after_job(db, job_id)
        db.close()
        release_memory()
        return True
    finally:
        db.close()


def release_memory() -> None:
    """Give a finished job's memory back. The C allocator keeps freed memory for reuse, so after one large pull the worker
    held its peak until the next deploy, and Railway bills memory held, not memory in use."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not glibc (a Mac, Alpine): nothing to trim
        pass


def _after_job(db, job_id) -> None:
    """A GA4 pull that measured lead events the client no longer uses queues the re-pull."""
    from app.services import lead_remeasure

    try:
        outcome = lead_remeasure.after_job(db, job_id)
        if outcome:
            logger.info("Job %s: lead events changed while it ran; remeasure %s", job_id, outcome.get("status"))
    except Exception:  # noqa: BLE001 — the daily cycle catches a missed re-pull
        db.rollback()
        logger.exception("Lead remeasure check failed after job %s", job_id)


def _maybe_daily_sync() -> None:
    from app.services import daily_sync

    db = SessionLocal()
    try:
        daily_sync.maybe_run_daily_sync(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Daily sync scheduler failed")
    finally:
        db.close()


def _maybe_check_results() -> None:
    from app.services.results import maybe_check_results

    db = SessionLocal()
    try:
        maybe_check_results(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Results check scheduler failed")
    finally:
        db.close()


def _maybe_send_health_digest() -> None:
    from app.services.health_digest import maybe_send_health_digest

    db = SessionLocal()
    try:
        maybe_send_health_digest(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Health digest scheduler failed")
    finally:
        db.close()


def _maybe_check_live() -> None:
    from app.services.task_verify import maybe_check_open

    db = SessionLocal()
    try:
        maybe_check_open(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Live check scheduler failed")
    finally:
        db.close()


def _maybe_pull_ads() -> None:
    from app.services.ads_pull import maybe_pull_ads

    db = SessionLocal()
    try:
        maybe_pull_ads(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Google Ads pull scheduler failed")
    finally:
        db.close()


def _maybe_pull_serp_features() -> None:
    from app.services.serp_features import maybe_pull_serp_features

    db = SessionLocal()
    try:
        maybe_pull_serp_features(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("SERP feature pull scheduler failed")
    finally:
        db.close()


def _maybe_run_month() -> None:
    from app.services.monthly_run import maybe_run_month

    db = SessionLocal()
    try:
        maybe_run_month(db)
    except Exception:  # noqa: BLE001 — scheduler must not stop the worker
        db.rollback()
        logger.exception("Monthly engine run scheduler failed")
    finally:
        db.close()


def _run_lane(lane: str) -> None:
    """A side lane: its own loop, so a long pull on the main lane never holds it up."""
    settings = get_settings()
    while True:
        try:
            worked = run_once(lane)
        except Exception:  # noqa: BLE001 — a lane must not die on one bad job
            logger.exception("Lane %s failed", lane)
            worked = False
        if not worked:
            time.sleep(settings.worker_poll_interval_seconds)


def main() -> None:
    settings = get_settings()
    logger.warning(
        "Worker security posture: %s (app_env=%r)",
        "PRODUCTION" if settings.is_production else "NON-PRODUCTION — hot reload active",
        settings.app_env,
    )
    logger.info(
        "Organic IQ worker started (poll=%.1fs, daily_sync=%s hour_utc=%s lookback=%sd)",
        settings.worker_poll_interval_seconds,
        settings.daily_sync_enabled,
        settings.daily_sync_hour_utc,
        settings.daily_sync_lookback_days,
    )
    from app.services.jobs import LANES

    for lane in LANES:
        threading.Thread(target=_run_lane, args=(lane,), name=f"lane-{lane}", daemon=True).start()
        logger.info("Lane %s running beside the main lane: %s", lane, ", ".join(sorted(LANES[lane])))
    while True:
        _maybe_daily_sync()
        _maybe_check_results()
        _maybe_send_health_digest()
        _maybe_pull_ads()
        _maybe_check_live()
        _maybe_pull_serp_features()
        _maybe_run_month()
        worked = run_once()
        if not worked:
            time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    main()
