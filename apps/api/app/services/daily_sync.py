from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from importlib import import_module

from sqlalchemy import func

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.settings import get_settings
from app.ingestion.staging_cleanup import purge_finished_staging
from app.models.client import WORKED_STATUSES, Client, ClientStatus
from app.models.integration import Integration, IntegrationProvider
from app.models.job import DataWatermark, SyncJob
from app.models.scheduler import SchedulerCheckpoint
from app.schemas import SyncJobCreate
from app.services.jobs import OverlappingJobError, enqueue_sync_job

logger = logging.getLogger("organiciq.daily_sync")

DAILY_CHECKPOINT = "daily_client_sync"

#: A full crawl per client per week. Weekly rather than monthly because the
#: engine now reads this crawl for technical findings: a page that starts
#: returning 404 should not go unreported for a month. The crawl costs no API
#: credits and no third-party rate limit — 35 clients at roughly five a day,
#: and the largest took 2m26s — so frequency is close to free.
SITE_CRAWL_INTERVAL_DAYS = 7
#: Older than this and the crawl is overdue, running on the next tick regardless
#: of its slot, so a worker outage cannot cost a client its turn.
SITE_CRAWL_STALE_DAYS = 14

#: How long a keyword's market data is treated as current. SE Ranking bills
#: per keyword looked up and volume and difficulty move slowly, so this is
#: asked once a month rather than on the daily cycle.

# Job sources per mapped integration provider.
_PROVIDER_SOURCES: dict[IntegrationProvider, tuple[str, ...]] = {
    IntegrationProvider.GSC: ("gsc_pages", "gsc_queries"),
    IntegrationProvider.GA4: ("ga4",),
    # se_ranking_audit is deliberately absent: the first-party crawl supplies
    # these facts now, and re-fetching the audit daily cost ~13 requests per
    # client per day for a crawl SE Ranking refreshes far less often. The job
    # stays registered and runnable on demand — it is how we would catch our own
    # crawler regressing.
    # SE Ranking's AI tracker is not pulled: AI visibility is the LLM tracker's, so what is shown is what is scored.
    IntegrationProvider.SE_RANKING: ("se_ranking_search",),
}


#: How many days behind "today" each source is asked for.
#:
#: Search Console is asked for fresh data (see `dataState` in the GSC client),
#: which reaches yesterday on most days; a finalised day arrives two to three
#: days late. A window that sits wholly inside whatever lag remains comes back
#: empty, and the pipeline then leaves the watermark where the facts stop, so a
#: late day is asked for again on the next run. RESTATEMENT_OVERLAP_DAYS covers
#: the days Google is still revising.
SOURCE_LAG_DAYS: dict[str, int] = {
    "gsc_pages": 1,
    "gsc_queries": 1,
    # GA4 keeps revising the current day; yesterday is the first stable one.
    "ga4": 1,
}

#: The newest fact each source writes. Read instead of the watermark on
#: purpose: a watermark is a claim about what was fetched, and the bug above
#: is exactly a watermark that advanced past data that was never there.
_FACT_FOR_SOURCE: dict[str, tuple[str, str, str]] = {
    "gsc_pages": ("app.models.gsc", "FactGscPage", "date"),
    "gsc_queries": ("app.models.gsc", "FactGscQueryPage", "date"),
    "ga4": ("app.models.ga4", "FactGa4Traffic", "date"),
    "se_ranking_search": ("app.models.seranking", "FactSerKeyword", "checked_at"),
}

#: A client that has fallen a long way behind still does not get asked for its
#: whole history in one job. It catches up over a few runs instead.
MAX_CATCHUP_DAYS = 60

#: Days of already-fetched data to re-request. Search Console restates recent
#: days, so the newest ones are refetched rather than trusted.
RESTATEMENT_OVERLAP_DAYS = 3


def _last_fact_date(db: Session, client_id, source: str) -> date | None:
    spec = _FACT_FOR_SOURCE.get(source)
    if spec is None:
        return None
    module_name, class_name, column = spec
    model = getattr(import_module(module_name), class_name)
    return (
        db.query(func.max(getattr(model, column)))
        .filter(model.client_id == client_id)
        .scalar()
    )


def _window_for_source(
    db: Session, client_id, source: str, lookback_days: int
) -> tuple[date, date]:
    """The window to ask this source for.

    Ends where the source's data can actually exist, and starts wherever this
    client's facts stop — so a client that has fallen behind catches up rather
    than asking for the same recent days forever.
    """
    end = date.today() - timedelta(days=SOURCE_LAG_DAYS.get(source, 0))
    default_start = end - timedelta(days=max(lookback_days, 1) - 1)

    last = _last_fact_date(db, client_id, source)
    if last is not None:
        catch_up = last - timedelta(days=RESTATEMENT_OVERLAP_DAYS)
        start = min(default_start, catch_up)
    else:
        start = default_start
    start = max(start, end - timedelta(days=MAX_CATCHUP_DAYS))
    return min(start, end), end


def _lookback_window(lookback_days: int) -> tuple[date, date]:
    end = date.today()
    start = end - timedelta(days=max(lookback_days, 1) - 1)
    return start, end


def _mapped_sources_by_client(db: Session) -> dict:
    rows = (
        db.query(Integration)
        .join(Client, Client.id == Integration.client_id)
        .filter(Client.status.in_(WORKED_STATUSES))
        .filter(Integration.external_property_id.isnot(None))
        .filter(Integration.external_property_id != "")
        .all()
    )
    by_client: dict = {}
    for row in rows:
        sources = _PROVIDER_SOURCES.get(row.provider, ())
        if not sources:
            continue
        by_client.setdefault(row.client_id, set()).update(sources)
    return by_client


def _lead_remeasure_due(db: Session, client_id) -> bool:
    from app.services import lead_remeasure

    client = db.get(Client, client_id)
    return client is not None and lead_remeasure.due(db, client)


def enqueue_daily_syncs(db: Session) -> dict[str, int]:
    """Enqueue overlapping lookback syncs for every client with mapped properties."""
    settings = get_settings()
    mapped = _mapped_sources_by_client(db)

    enqueued = 0
    skipped = 0
    errors = 0

    for client_id, sources in mapped.items():
        for source in sorted(sources):
            try:
                if source == "ga4" and _lead_remeasure_due(db, client_id):
                    # The re-pull covers the daily window too, and is the one GA4 job allowed.
                    from app.services import lead_remeasure

                    outcome = lead_remeasure.queue(db, db.get(Client, client_id), "Retrying the lead remeasure")
                    if outcome.get("status") == "queued":
                        enqueued += 1
                        continue
                start, end = _window_for_source(
                    db, client_id, source, settings.daily_sync_lookback_days
                )
                enqueue_sync_job(
                    db,
                    client_id,
                    SyncJobCreate(source=source, start_date=start, end_date=end),
                )
                enqueued += 1
            except OverlappingJobError:
                skipped += 1
            except Exception:  # noqa: BLE001
                errors += 1
                logger.exception(
                    "Daily sync enqueue failed client=%s source=%s", client_id, source
                )

    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "clients": len(mapped)}



def _crawl_slot(client_id) -> int:
    """
    The day of the 28-day cycle a client crawls on.

    Derived from the client id so it is stable and evenly spread: every client
    gets its own day, nothing bunches, and no state is needed to remember whose
    turn it is. Crawling all 35 clients on the same morning would be a spike of
    outbound traffic for no reason.
    """
    digest = hashlib.sha256(str(client_id).encode("utf-8")).hexdigest()
    return int(digest, 16) % SITE_CRAWL_INTERVAL_DAYS


def _site_crawl_due(client_id, last_crawl: date | None, today: date) -> bool:
    if last_crawl is None:
        # Never crawled: go now. The slot spreads a recurring load across the
        # week, and there is nothing recurring to spread yet — waiting for it
        # left a client just connected with no pages for up to six days, and
        # the crawl is what conversion pages, page stages and the keyword map
        # all read.
        return True
    age = (today - last_crawl).days
    if age >= SITE_CRAWL_STALE_DAYS:
        return True
    if age < SITE_CRAWL_INTERVAL_DAYS:
        return False
    return today.toordinal() % SITE_CRAWL_INTERVAL_DAYS == _crawl_slot(client_id)


def enqueue_due_site_crawls(db: Session) -> dict[str, int]:
    """Enqueue a full crawl for every client whose turn has come round."""
    settings = get_settings()
    if not settings.site_crawl_enabled:
        return {"enqueued": 0, "skipped": 0, "errors": 0, "due": 0}

    today = date.today()
    last_by_client = {
        row.client_id: row.fact_through_date
        for row in db.query(DataWatermark).filter(DataWatermark.source == "site_crawl")
    }

    # Onboarding clients are crawled too: the engine reads the crawl, and
    # this filtered on ACTIVE alone, so 17 of 24 clients were never crawled
    # on schedule and two of them showed a stuck job from the last outage.
    clients = (
        db.query(Client)
        .filter(Client.status.in_(WORKED_STATUSES), Client.domain.isnot(None))
        .all()
    )
    # A client with no good crawl yet is "due" every day by the rule below. If
    # the site turns the crawler away, that is a failed job a day for as long
    # as it stays blocked. One attempt per interval is enough.
    recently_tried = {
        row[0]
        for row in db.query(SyncJob.client_id).filter(
            SyncJob.source == "site_crawl",
            SyncJob.created_at >= datetime.now(timezone.utc) - timedelta(days=SITE_CRAWL_INTERVAL_DAYS),
        )
    }

    enqueued = skipped = errors = due = 0
    for client in clients:
        if not (client.domain or "").strip():
            continue
        last_crawl = last_by_client.get(client.id)
        if last_crawl is None and client.id in recently_tried:
            continue
        if not _site_crawl_due(client.id, last_crawl, today):
            continue
        due += 1
        try:
            enqueue_sync_job(
                db,
                client.id,
                SyncJobCreate(source="site_crawl", start_date=today, end_date=today),
            )
            enqueued += 1
        except OverlappingJobError:
            skipped += 1
        except Exception:  # noqa: BLE001
            errors += 1
            logger.exception("Site crawl enqueue failed client=%s", client.id)

    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "due": due}


#: Bing reports by week, so a pull more often than weekly has nothing new to read.
BING_SYNC_INTERVAL_DAYS = 7
#: A pull that failed (no data, a key problem) is tried again after this long, not every day.
BING_RETRY_DAYS = 2


def enqueue_due_bing_syncs(db: Session) -> dict[str, int]:
    """Pull Bing query statistics weekly for every worked client that has a Bing site saved."""
    from app.models.client_bing_site import ClientBingSite
    from app.services.bing_sync import BING_SOURCE

    if not get_settings().bing_webmaster_api_key.strip():
        return {"enqueued": 0, "skipped": 0, "errors": 0, "due": 0}

    now = datetime.now(timezone.utc)
    last_ok = {
        row.client_id: row.last_successful_sync_at
        for row in db.query(DataWatermark).filter(DataWatermark.source == BING_SOURCE)
    }
    tried = {
        row[0]
        for row in db.query(SyncJob.client_id).filter(
            SyncJob.source == BING_SOURCE, SyncJob.created_at >= now - timedelta(days=BING_RETRY_DAYS)
        )
    }
    clients = (
        db.query(Client)
        .join(ClientBingSite, ClientBingSite.client_id == Client.id)
        .filter(Client.status.in_(WORKED_STATUSES))
        .all()
    )
    enqueued = skipped = errors = due = 0
    today = now.date()
    for client in clients:
        ok = last_ok.get(client.id)
        if (ok is not None and now - ok < timedelta(days=BING_SYNC_INTERVAL_DAYS)) or client.id in tried:
            continue
        due += 1
        try:
            enqueue_sync_job(db, client.id, SyncJobCreate(source=BING_SOURCE, start_date=today, end_date=today))
            enqueued += 1
        except OverlappingJobError:
            skipped += 1
        except Exception:  # noqa: BLE001
            errors += 1
            logger.exception("Bing sync enqueue failed client=%s", client.id)
    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "due": due}


#: A run asks every prompt on every platform and is billed per call (about 6 cents a client). Weekly, so share of voice rests on several runs a month.
LLM_RUN_INTERVAL_DAYS = 7
LLM_RETRY_DAYS = 3
LLM_CADENCE_INTERVALS = {
    "daily": timedelta(hours=20),
    "weekly": timedelta(days=7),
    "monthly": timedelta(days=30),
}


def enqueue_due_llm_runs(db: Session) -> dict[str, int]:
    """Queue an LLM visibility run per client cadence (daily/weekly/monthly) when due."""
    from app.llm_visibility import platforms, runner
    from app.models.llm_visibility import ClientLlmSettings, LlmRun

    if not platforms.enabled_platforms():
        return {"enqueued": 0, "skipped": 0, "errors": 0, "due": 0}
    now = datetime.now(timezone.utc)
    last_run = {
        cid: started
        for cid, started in db.query(LlmRun.client_id, func.max(LlmRun.started_at)).group_by(LlmRun.client_id)
    }
    cadence_by_client = {
        cid: cadence
        for cid, cadence in db.query(ClientLlmSettings.client_id, ClientLlmSettings.check_cadence)
    }
    last_tried = {
        cid: created_at
        for cid, created_at in (
            db.query(SyncJob.client_id, func.max(SyncJob.created_at))
            .filter(SyncJob.source == runner.SOURCE)
            .group_by(SyncJob.client_id)
        )
    }
    enqueued = skipped = errors = due = 0
    today = now.date()
    for client in db.query(Client).filter(Client.status.in_(WORKED_STATUSES)).all():
        cadence = cadence_by_client.get(client.id, "weekly")
        min_interval = LLM_CADENCE_INTERVALS.get(cadence, timedelta(days=LLM_RUN_INTERVAL_DAYS))
        retry_window = timedelta(hours=20) if cadence == "daily" else timedelta(days=LLM_RETRY_DAYS)
        started = last_run.get(client.id)
        tried_at = last_tried.get(client.id)
        if (started is not None and now - started < min_interval) or (
            tried_at is not None and now - tried_at < retry_window
        ):
            continue
        if not runner.prompts_for(db, client):
            continue
        due += 1
        try:
            enqueue_sync_job(db, client.id, SyncJobCreate(source=runner.SOURCE, start_date=today, end_date=today, params={"triggered_by": "scheduler"}))
            enqueued += 1
        except OverlappingJobError:
            skipped += 1
        except Exception:  # noqa: BLE001
            errors += 1
            logger.exception("LLM run enqueue failed client=%s", client.id)
    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "due": due}


def enqueue_due_keyword_metrics(db: Session) -> dict[str, int]:
    """Price every client's tracked keywords, monthly.

    This job was registered and runnable but never scheduled, so the only
    client with volume and difficulty was the one it had been run for by
    hand. Everywhere else the keyword map showed "—" in both columns, and
    the rules that weigh a term by what winning it is worth were estimating
    without the one input that says how hard it is.

    Due when a client has a tracked term with no market data, or data older
    than a month — and only those terms are bought. Adding one keyword used
    to re-price the whole list.
    """
    from app.ingestion.dataforseo.keyword_metrics import keywords_to_price
    from app.integrations import dataforseo

    if not dataforseo.configured():
        logger.warning("Keyword metrics not enqueued: DataForSEO is not configured")
        return {"enqueued": 0, "skipped": 0, "errors": 0, "due": 0}
    today = date.today()
    # Every active client, not only those with a tracked term: the demand a
    # site has no page for is priced too, and a client with an empty watchlist
    # is where that matters most.
    clients = db.query(Client).filter(Client.status == ClientStatus.ACTIVE).all()

    enqueued = skipped = errors = due = 0
    for client in clients:
        # Due only when there is something to buy. The job itself asks for just
        # those terms, so the two agree on what "due" means.
        if not keywords_to_price(db, client.id, today=today):
            continue
        due += 1
        try:
            from app.ingestion.seranking.pipeline_domain import resolve_source

            enqueue_sync_job(
                db,
                client.id,
                SyncJobCreate(
                    source="dataforseo_keyword_metrics",
                    start_date=today,
                    end_date=today,
                    params={"source": resolve_source(client)},
                ),
            )
            enqueued += 1
        except OverlappingJobError:
            skipped += 1
        except Exception:  # noqa: BLE001
            errors += 1
            logger.exception("Keyword metrics enqueue failed client=%s", client.id)

    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "due": due}


#: Days to wait after a competitor read that failed before queueing it again.
COMPETITOR_RETRY_DAYS = 3


def enqueue_due_competitor_keywords(db: Session) -> dict[str, int]:
    """Read each client's closest competitors' rankings, at most monthly.

    About $0.13 a competitor, three competitors a client, billed by DataForSEO. A client
    whose crawl is too thin to compare against is skipped: the rankings would
    be bought and then unusable, which is how the SiteGround-blocked clients
    would otherwise spend credits for nothing.
    """
    from app.ingestion.dataforseo.competitor_keywords import competitors_to_pull
    from app.ingestion.seranking.pipeline_domain import resolve_source
    from app.integrations import dataforseo
    from app.models.crawl import FactCrawlPageSnapshot
    from app.services.content_gap_signals import MIN_CRAWLED_PAGES

    if not dataforseo.configured():
        logger.warning("Competitor keywords not enqueued: DataForSEO is not configured")
        return {"enqueued": 0, "skipped": 0, "errors": 0, "due": 0}
    from app.models.job import SyncJobStatus

    today = date.today()
    clients = db.query(Client).filter(Client.status == ClientStatus.ACTIVE).all()
    recent = datetime.now(timezone.utc) - timedelta(days=COMPETITOR_RETRY_DAYS)

    enqueued = skipped = errors = due = 0
    for client in clients:
        if not competitors_to_pull(db, client, today=today):
            continue
        # A competitor that failed is still due, and a request that timed out
        # may have been billed: wait a few days rather than pay for it daily.
        tried_lately = (
            db.query(SyncJob.id)
            .filter(
                SyncJob.client_id == client.id,
                SyncJob.source.in_(
                    ("dataforseo_competitor_keywords", "se_ranking_competitor_keywords")
                ),
                SyncJob.status.in_((SyncJobStatus.FAILED, SyncJobStatus.PARTIAL)),
                SyncJob.created_at >= recent,
            )
            .first()
        )
        if tried_lately:
            continue
        crawled = (
            db.query(FactCrawlPageSnapshot.id)
            .filter(
                FactCrawlPageSnapshot.client_id == client.id,
                FactCrawlPageSnapshot.indexable.is_(True),
            )
            .limit(MIN_CRAWLED_PAGES)
            .count()
        )
        if crawled < MIN_CRAWLED_PAGES:
            continue
        due += 1
        try:
            enqueue_sync_job(
                db,
                client.id,
                SyncJobCreate(
                    source="dataforseo_competitor_keywords",
                    start_date=today,
                    end_date=today,
                    params={"source": resolve_source(client)},
                ),
            )
            enqueued += 1
        except OverlappingJobError:
            skipped += 1
        except Exception:  # noqa: BLE001
            errors += 1
            logger.exception("Competitor keywords enqueue failed client=%s", client.id)

    return {"enqueued": enqueued, "skipped": skipped, "errors": errors, "due": due}


def maybe_run_daily_sync(db: Session) -> bool:
    """
    If daily sync is due (UTC hour reached and not yet run today), enqueue jobs.

    Returns True when a daily run was attempted.
    """
    settings = get_settings()
    if not settings.daily_sync_enabled:
        return False

    now = datetime.now(timezone.utc)
    if now.hour < settings.daily_sync_hour_utc:
        return False

    today = now.date()
    # Lock the checkpoint row: with more than one worker, an unlocked
    # read-then-write lets two of them both decide the run is due and enqueue
    # the whole cycle twice.
    checkpoint = (
        db.query(SchedulerCheckpoint)
        .filter(SchedulerCheckpoint.name == DAILY_CHECKPOINT)
        .with_for_update()
        .one_or_none()
    )
    if checkpoint is None:
        checkpoint = SchedulerCheckpoint(name=DAILY_CHECKPOINT, last_run_date=None)
        db.add(checkpoint)
        try:
            db.flush()
        except IntegrityError:
            # Another worker created it first; it owns this run.
            db.rollback()
            return False

    if checkpoint.last_run_date == today:
        db.rollback()
        return False

    stats = enqueue_daily_syncs(db)
    crawl_stats = enqueue_due_site_crawls(db)
    bing_stats = enqueue_due_bing_syncs(db)
    llm_stats = enqueue_due_llm_runs(db)
    metric_stats = enqueue_due_keyword_metrics(db)
    competitor_stats = enqueue_due_competitor_keywords(db)
    checkpoint.last_run_date = today
    checkpoint.updated_at = now
    db.commit()
    try:
        purge_finished_staging(db)
    except Exception:  # noqa: BLE001 — leftovers cost storage; they must not cost the day's sync
        db.rollback()
        logger.exception("Staging sweep failed")
    window_start, window_end = _lookback_window(settings.daily_sync_lookback_days)
    logger.info(
        "Daily sync enqueued clients=%s enqueued=%s skipped=%s errors=%s window=%s→%s",
        stats["clients"],
        stats["enqueued"],
        stats["skipped"],
        stats["errors"],
        window_start,
        window_end,
    )
    if crawl_stats["due"]:
        logger.info(
            "Site crawls due=%s enqueued=%s skipped=%s errors=%s",
            crawl_stats["due"],
            crawl_stats["enqueued"],
            crawl_stats["skipped"],
            crawl_stats["errors"],
        )
    if llm_stats["due"]:
        logger.info(
            "LLM runs due=%s enqueued=%s skipped=%s errors=%s",
            llm_stats["due"],
            llm_stats["enqueued"],
            llm_stats["skipped"],
            llm_stats["errors"],
        )
    if bing_stats["due"]:
        logger.info(
            "Bing syncs due=%s enqueued=%s skipped=%s errors=%s",
            bing_stats["due"],
            bing_stats["enqueued"],
            bing_stats["skipped"],
            bing_stats["errors"],
        )
    if metric_stats["due"]:
        logger.info(
            "Keyword metrics due=%s enqueued=%s skipped=%s errors=%s",
            metric_stats["due"],
            metric_stats["enqueued"],
            metric_stats["skipped"],
            metric_stats["errors"],
        )
    if competitor_stats["due"]:
        logger.info(
            "Competitor keywords due=%s enqueued=%s skipped=%s errors=%s",
            competitor_stats["due"],
            competitor_stats["enqueued"],
            competitor_stats["skipped"],
            competitor_stats["errors"],
        )
    return True
