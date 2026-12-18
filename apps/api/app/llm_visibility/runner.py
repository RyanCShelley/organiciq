"""Run the watchlist's paired prompts against every platform that has a key, and keep what each answered."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.llm_visibility import analyze as analysis
from app.llm_visibility import platforms
from app.models.client import Client
from app.services.jobs import check_stop
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.services.jobs import ACTIVE_JOB_STATUSES
from app.models.llm_visibility import ClientLlmPrompt, ClientLlmSettings, LlmResponse, LlmRun
from app.models.watchlist import WatchlistBucket, WatchlistKeyword
from app.services.competitors import bare_domain

logger = logging.getLogger("organiciq.llm_visibility")

SOURCE = "llm_visibility"
#: Calls in flight at once, per platform.
PER_PLATFORM_CONCURRENCY = 4


class NothingToRun(Exception):
    """No prompts, or no platform with a key."""


def _stem(domain: str) -> str:
    """`mineralfusion.com` -> `mineralfusion`."""
    return bare_domain(domain).rsplit(".", 1)[0]


def default_patterns(name: str, domain: str) -> list[str]:
    seen: dict[str, None] = {}
    for value in (name, _stem(domain), bare_domain(domain)):
        v = " ".join((value or "").lower().split())
        if v:
            seen[v] = None
    return list(seen)


def brand_config(db: Session, client: Client) -> analysis.BrandConfig:
    """How to spot this client and its competitors, from saved patterns where there are any."""
    saved = db.query(ClientLlmSettings).filter(ClientLlmSettings.client_id == client.id).one_or_none()
    name = (saved.brand_name if saved and saved.brand_name else client.client_name).strip()
    patterns = list(saved.brand_patterns) if saved and saved.brand_patterns else default_patterns(name, client.domain)
    overrides = (saved.competitors if saved else None) or {}
    competitors: list[tuple[str, list[str]]] = []
    for domain in client.competitor_domains or []:
        bare = bare_domain(domain)
        override = overrides.get(bare) or {}
        competitors.append(
            (
                override.get("name") or _stem(bare).title(),
                [p.lower() for p in override.get("patterns") or default_patterns(_stem(bare), bare)],
            )
        )
    return analysis.BrandConfig(name, [p.lower() for p in patterns], bare_domain(client.domain), competitors)


def asks_memory(db: Session, client: Client) -> bool:
    """Whether this client's runs also ask each platform with web search off. On unless it was switched off."""
    saved = db.query(ClientLlmSettings.ask_memory).filter(ClientLlmSettings.client_id == client.id).scalar()
    return True if saved is None else bool(saved)


def clean_prompt(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def prompts_for(db: Session, client: Client) -> list[dict]:
    """What a run asks: the watchlist keywords' paired prompts (the bucket is the topic), then the client's own extra prompts."""
    rows = (
        db.query(WatchlistKeyword, WatchlistBucket.name)
        .join(WatchlistBucket, WatchlistBucket.id == WatchlistKeyword.bucket_id)
        .filter(WatchlistKeyword.client_id == client.id)
        .order_by(WatchlistBucket.sort_order, WatchlistBucket.name, WatchlistKeyword.keyword)
        .all()
    )
    out = []
    seen: set[str] = set()
    for keyword, bucket in rows:
        prompt = clean_prompt(keyword.paired_ai_prompt)
        if prompt and prompt.lower() not in seen:
            seen.add(prompt.lower())
            out.append({"prompt": prompt, "keyword": keyword.keyword, "cluster": bucket, "extra": False})
    extras = db.query(ClientLlmPrompt).filter(ClientLlmPrompt.client_id == client.id).order_by(ClientLlmPrompt.topic_cluster, ClientLlmPrompt.created_at).all()
    for row in extras:
        if row.prompt_key not in seen:
            seen.add(row.prompt_key)
            out.append({"prompt": row.prompt, "keyword": None, "cluster": row.topic_cluster, "extra": True})
    return out


#: Column widths in `llm_responses`, so a long value is cut rather than failing the write.
_WIDTHS = {"platform": 32, "reading": 16, "model": 64, "visibility_type": 24, "position": 64, "topic_cluster": 160, "keyword": 400}


def _no_nul(value):
    """Postgres refuses text with a NUL character in it, and a model's answer can carry one."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_no_nul(v) for v in value]
    return value


def clean_row(row: dict) -> dict:
    """A row safe to write: no NUL characters, and no value wider than its column."""
    out = {k: _no_nul(v) for k, v in row.items()}
    for key, width in _WIDTHS.items():
        if isinstance(out.get(key), str):
            out[key] = out[key][:width]
    return out


def close_orphaned_runs(db: Session, client_id: UUID) -> int:
    """Mark failed any run still "running" that no queued or running job is behind.

    The worker can stop part way through a run (a deploy, a restart, the stuck-job sweep), and the run row was then
    left "running" for ever: the screen showed a run in progress that would never finish, and no reason.
    """
    if db.query(SyncJob.id).filter(SyncJob.client_id == client_id, SyncJob.source == SOURCE, SyncJob.status.in_(ACTIVE_JOB_STATUSES)).first():
        return 0
    stuck = db.query(LlmRun).filter(LlmRun.client_id == client_id, LlmRun.status == "running").all()
    if not stuck:
        return 0
    last = (
        db.query(SyncJob.error_message)
        .filter(SyncJob.client_id == client_id, SyncJob.source == SOURCE)
        .order_by(SyncJob.created_at.desc())
        .limit(1)
        .scalar()
    )
    for run in stuck:
        run.status = "failed"
        run.error = (last or "The run stopped before it finished (the worker restarted or the job was cleared).")[:500]
        run.completed_at = datetime.now(timezone.utc)
    db.commit()
    return len(stuck)


def _ask_one(platform: str, item: dict, config: analysis.BrandConfig, reading: str = platforms.SEARCH) -> dict:
    """One prompt on one platform, one reading, analysed. Never raises: an error becomes an Error row."""
    base = {
        "platform": platforms.DISPLAY[platform], "reading": reading, "model": platforms.model(platform),
        "query_text": item["prompt"], "keyword": item["keyword"], "topic_cluster": item["cluster"],
    }
    try:
        answer = platforms.ask(platform, item["prompt"], reading)
        result = analysis.analyze(answer.text, answer.citations, config)
        by_name = analysis.names_brand(item["prompt"], config)
        known = [config.brand_name, *(name for name, _ in config.competitors)]
        return {
            **base,
            "visibility_type": analysis.visibility_type(result, by_name),
            "asked_by_name": by_name,
            "brand_mentioned": result.brand_mentioned,
            "url_cited": result.url_cited,
            "cited_urls": result.cited_urls,
            "position": result.position,
            "sources_count": len(answer.citations),
            "competitors_mentioned": result.competitors_mentioned,
            "all_brands_ordered": result.all_brands_ordered,
            "other_brands_mentioned": analysis.extract_other_brands(answer.text, known),
            "brand_rank": result.brand_rank,
            "total_brands": len(result.all_brands_ordered),
            "full_response": answer.text,
            "tokens_used": answer.input_tokens + answer.output_tokens,
            "estimated_cost_usd": answer.cost_usd if answer.cost_usd is not None else platforms.cost_usd(platform, answer.input_tokens, answer.output_tokens, answer.searches),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {**base, "visibility_type": "Error", "error": str(exc)[:500]}


def _save(db: Session, run_id: UUID, client_id: UUID, row: dict) -> bool:
    """Write one answer; False if it had to be kept as an Error row. One answer that will not save must not end the run."""
    try:
        db.add(LlmResponse(run_id=run_id, client_id=client_id, **clean_row(row)))
        db.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("LLM visibility answer would not save run=%s platform=%s", run_id, row.get("platform"))
        keep = ("platform", "reading", "model", "query_text", "keyword", "topic_cluster")
        db.add(LlmResponse(run_id=run_id, client_id=client_id, **clean_row({k: row.get(k) for k in keep}),
                           visibility_type="Error", error=f"The answer would not save: {exc}"[:500]))
        db.commit()
        return False


def run_for_client(db: Session, client: Client, *, triggered_by: str = "scheduler") -> LlmRun:
    items = prompts_for(db, client)
    chosen = platforms.enabled_platforms()
    if not items:
        raise NothingToRun("This client's watchlist has no paired AI prompts.")
    if not chosen:
        raise NothingToRun("No AI platform has an API key on this install.")

    config = brand_config(db, client)
    memory = asks_memory(db, client)
    asks = [(p, reading) for p in chosen for reading in platforms.readings_for(p, memory=memory)]
    run = LlmRun(client_id=client.id, platforms=chosen, total_calls=len(items) * len(asks), triggered_by=triggered_by)
    db.add(run)
    db.commit()
    run_id, client_id = run.id, client.id

    errors = 0
    cost = 0.0
    try:
        # One pool per platform, all running together; results are written here, in one thread and one session.
        pools = {p: ThreadPoolExecutor(max_workers=PER_PLATFORM_CONCURRENCY) for p in chosen}
        try:
            futures = [pools[p].submit(_ask_one, p, item, config, reading) for p, reading in asks for item in items]
            for future in as_completed(futures):
                check_stop()
                row = future.result()
                saved = _save(db, run_id, client_id, row)
                errors += 1 if row["visibility_type"] == "Error" or not saved else 0
                cost += float(row.get("estimated_cost_usd") or 0)
        finally:
            for pool in pools.values():
                # cancel_futures: on a stop, the answers not yet asked are dropped instead of all being paid for.
                pool.shutdown(wait=True, cancel_futures=True)
        status, message = "completed", None
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        status, message = "failed", str(exc)[:500]
        logger.exception("LLM visibility run failed client=%s", client_id)

    run = db.get(LlmRun, run_id)
    run.status, run.error = status, message
    run.total_errors = errors
    run.estimated_cost_usd = round(cost, 4)
    run.completed_at = datetime.now(timezone.utc)
    db.commit()
    return run


def run_llm_visibility_job(db: Session, job: SyncJob) -> SyncJob:
    """The worker's entry: run the client's prompts and record the outcome on the job."""
    try:
        client = db.query(Client).filter(Client.id == job.client_id).one()
        job.status = SyncJobStatus.FETCHING
        db.commit()
        run = run_for_client(db, client, triggered_by=(job.params_json or {}).get("triggered_by", "scheduler"))
        job.records_fetched = run.total_calls
        job.records_written = (run.total_calls or 0) - run.total_errors
        job.validation_status = ValidationStatus.PASSED if run.status == "completed" and run.total_errors < (run.total_calls or 1) else ValidationStatus.FAILED
        job.status = SyncJobStatus.SUCCESSFUL if run.status == "completed" and job.validation_status == ValidationStatus.PASSED else SyncJobStatus.PARTIAL
        job.error_message = f"{run.total_calls} calls, {run.total_errors} errors, about ${float(run.estimated_cost_usd or 0):.2f}" + (f"; {run.error}" if run.error else "")
        job.fact_watermark = run.started_at.date()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        job = db.get(SyncJob, job.id)
        job.status = SyncJobStatus.FAILED
        job.error_message = str(exc)[:500]
    job.completed_at = datetime.now(timezone.utc)
    db.commit()
    return job


def last_failure(db: Session, client_id: UUID) -> dict | None:
    """The newest run job, if it ended badly and nothing has run since: what the screen says when a run stops.

    Without it a run that failed left the screen as it was before, with the spinner gone and no reason given.
    """
    job = (
        db.query(SyncJob)
        .filter(SyncJob.client_id == client_id, SyncJob.source == SOURCE)
        .order_by(SyncJob.created_at.desc())
        .first()
    )
    if job is None or job.status not in (SyncJobStatus.FAILED, SyncJobStatus.PARTIAL):
        return None
    run = (
        db.query(LlmRun)
        .filter(LlmRun.client_id == client_id, LlmRun.started_at >= job.created_at)
        .order_by(LlmRun.started_at.desc())
        .first()
    )
    message = (run.error if run is not None and run.error else None) or job.error_message or "The run stopped without a reason."
    return {
        "at": (job.completed_at or job.created_at).isoformat(),
        "status": job.status.value,
        "message": message,
        # A run that finished but every answer errored is still on screen, with its errors listed there.
        "run_completed": bool(run is not None and run.status == "completed"),
    }


def latest_runs(db: Session, client_id: UUID, limit: int = 12) -> list[LlmRun]:
    return (
        db.query(LlmRun)
        .filter(LlmRun.client_id == client_id, LlmRun.status == "completed")
        .order_by(LlmRun.started_at.desc())
        .limit(limit)
        .all()
    )
