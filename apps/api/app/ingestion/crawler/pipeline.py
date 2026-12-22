"""Run a first-party crawl and publish it as crawl facts.

Writes under its own crawl source, so it sits alongside SE Ranking's Website
Audit rather than replacing it. Nothing reads these rows yet: the point of the
parallel period is to diff the two before anything is switched over.
"""

from __future__ import annotations

import hashlib
import asyncio
from urllib.parse import urlsplit
import logging
from collections import Counter
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.decisions.action_context import classify_page
from app.ingestion.crawler.eligibility import metadata_candidate
from app.ingestion.crawler.fetch import (
    CrawledPage,
    USER_AGENT,
    CrawlResult,
    crawl_site,
    page_limit_for,
    classify_alternates,
)
from app.models.client import Client
from app.models.gsc import FactGscPage
from app.models.crawl import (
    CRAWL_SOURCE_FIRST_PARTY,
    FactCrawlInternalLink,
    FactCrawlPageIssue,
    FactCrawlPageSchema,
    FactCrawlPageSnapshot,
)
from app.models.job import DataWatermark, SyncJob, SyncJobStatus, ValidationStatus

logger = logging.getLogger("organiciq.crawler")

WATERMARK_SOURCE = "site_crawl"
UPSERT_BATCH_SIZE = 500
#: A ceiling on edges stored per crawl. A page template with a hundred links on
#: every one of five thousand pages is half a million rows of navigation we have
#: already classified as template and would never query.
MAX_STORED_LINKS = 100_000


def _sitemap_failure_note(result) -> str | None:
    """Why the declared sitemap did not work, in the words of the failure.

    "Not found" sent people looking for a sitemap that was never missing:
    SMA's robots.txt declares /sitemap_index.xml and that URL returns 404,
    which is a different job from finding where the sitemap really is.
    """
    if not getattr(result, "sitemap_failures", None):
        return None
    url, reason = result.sitemap_failures[0]
    return f"sitemap declared at {url} {reason}"


def _duplicate_keys(pages: list[CrawledPage], attribute: str) -> set[str]:
    """Values that appear on more than one indexable page."""
    counts = Counter(
        getattr(page.parsed, attribute).strip().lower()
        for page in pages
        if page.parsed is not None and page.indexable and getattr(page.parsed, attribute).strip()
    )
    return {value for value, count in counts.items() if count > 1}


def _hosts_from_search_console(db: Session, client: Client) -> tuple[str, ...]:
    """Subdomains this client actually has, according to Search Console.

    The link graph only reaches a subdomain the main site links to, and the
    ones that matter often have no inbound link at all: a landing-page host
    exists so campaigns can point at it directly. Guessing candidates would
    be a port scan; Search Console already knows, because Google indexed
    them.
    """
    apex = (client.domain or "").strip().lower().removeprefix("www.").split("/", 1)[0]
    if not apex:
        return ()
    rows = (
        db.query(FactGscPage.normalized_url)
        .filter(FactGscPage.client_id == client.id)
        .distinct()
        .limit(5000)
        .all()
    )
    hosts: set[str] = set()
    for (url,) in rows:
        host = (urlsplit(url or "").hostname or "").lower().removeprefix("www.")
        if host and host != apex and host.endswith(f".{apex}"):
            hosts.add(host)
    return tuple(sorted(hosts))


def _snapshot_rows(
    client_id: Any, result: CrawlResult, *, snapshot_date: date
) -> list[dict[str, Any]]:
    classify_alternates(result.pages)
    candidates = [p for p in result.pages if p.indexable and metadata_candidate(p.normalized_url)]
    eligible = {p.normalized_url for p in candidates}
    duplicate_titles = _duplicate_keys(candidates, "title")
    duplicate_descriptions = _duplicate_keys(candidates, "description")

    rows: list[dict[str, Any]] = []
    for page in result.pages:
        parsed = page.parsed
        title = parsed.title if parsed else ""
        description = parsed.description if parsed else ""
        rows.append(
            {
                "client_id": client_id,
                "source": CRAWL_SOURCE_FIRST_PARTY,
                "snapshot_date": snapshot_date,
                "raw_url": page.raw_url,
                "normalized_url": page.normalized_url,
                "indexable": page.indexable,
                "status_code": page.status_code,
                "canonical_url": parsed.canonical_url if parsed else None,
                "inbound_internal_links": page.inbound_internal_links,
                "inbound_editorial_links": page.inbound_editorial_links,
                "word_count": parsed.word_count if parsed else 0,
                "in_sitemap": page.in_sitemap,
                # Empty string means "crawled and absent"; null would read as
                # "never looked", which is a different finding.
                "title": title if parsed else None,
                "description": description if parsed else None,
                "title_duplicate": page.normalized_url in eligible and bool(title.strip())
                and title.strip().lower() in duplicate_titles,
                "description_duplicate": page.normalized_url in eligible and bool(description.strip())
                and description.strip().lower() in duplicate_descriptions,
                "robots": parsed.robots if parsed else None,
                "blocked_by_robots": page.blocked_by_robots,
                "redirect_url": page.redirect_url,
                "redirect_count": page.redirect_count,
                # A 200 that says 404. Only meaningful on a page that actually
                # returned a success — on a real 404 it is just the error text.
                "soft_404": bool(
                    parsed
                    and parsed.says_not_found
                    and page.status_code is not None
                    and 200 <= page.status_code < 300
                ),
                "blocked_resources": page.blocked_resources,
                # Only from a page we actually fetched. A 403 challenge page
                # parses cleanly and contains no form, so recording zero here
                # said "this page has no way to convert" about a homepage that
                # simply blocked the crawler — and prescribed restoring a call
                # to action that was never missing. Unknown is null.
                "conversion_elements": (
                    parsed.conversion_elements
                    if parsed is not None
                    and page.status_code is not None
                    and 200 <= page.status_code < 300
                    else None
                ),
                # Same rule as conversion elements: only from a page we
                # actually read. A challenge page has no headings either,
                # and recording an empty list would tell 3a that a page
                # answers nothing when we never saw it.
                "sections": (
                    [
                        {
                            "level": section.level,
                            "heading": section.heading,
                            "first_paragraph": section.first_paragraph,
                            "has_table": section.has_table,
                            "has_list": section.has_list,
                            "has_stat": section.has_stat,
                        }
                        for section in parsed.sections
                    ]
                    if parsed is not None
                    and page.status_code is not None
                    and 200 <= page.status_code < 300
                    else None
                ),
                "faq_questions": (
                    list(parsed.faq_questions)
                    if parsed is not None
                    and page.status_code is not None
                    and 200 <= page.status_code < 300
                    else None
                ),
                # Already None where the page carried no date, so this one
                # needs no 2xx guard of its own beyond having been parsed.
                "content_updated_on": (
                    parsed.content_updated_on if parsed is not None else None
                ),
                "content_updated_source": (
                    parsed.content_updated_source if parsed is not None else None
                ),
                "page_type": classify_page(
                    page.normalized_url,
                    schema_types=[b.schema_type for b in parsed.schema_blocks if b.schema_type] if parsed else None,
                    title=title or None,
                    h1=(parsed.h1 if parsed else None) or None,
                )["type"],
                # Same rule again: only from a page that was read.
                "paragraphs": (
                    list(parsed.paragraphs)
                    if parsed is not None
                    and page.status_code is not None
                    and 200 <= page.status_code < 300
                    else None
                ),
            }
        )
    for row in rows:
        row["content_hash"] = content_hash(row["paragraphs"])
    return rows


#: How long the version of a page before its last change is kept.
PREVIOUS_KEPT_DAYS = 30


def content_hash(paragraphs: list[dict[str, Any]] | None) -> str | None:
    """A fingerprint of a page's body text. None for a page that was not read: unknown, not empty."""
    if paragraphs is None:
        return None
    return hashlib.sha1("\n".join(p.get("text") or "" for p in paragraphs).encode("utf-8")).hexdigest()


def carry_changes(rows: list[dict[str, Any]], before: dict[str, Any], *, today: date) -> None:
    """Set each new row's change history from the row it replaces.

    The crawl replaces its pages whole, so what was there has to be read first. A page whose body differs from
    last time is dated today and keeps the version it replaced; that earlier version is dropped 30 days on.
    A page seen for the first time, or not read this time, has no change to report.
    """
    for row in rows:
        old = before.get(row["normalized_url"])
        row["content_changed_on"] = row["previous_paragraphs"] = row["previous_replaced_on"] = None
        if old is None:
            continue
        if row["content_hash"] is None:
            # Not read this time. What was known stands; a failed read is not a change to the page.
            row["content_hash"], row["paragraphs"] = old.content_hash, old.paragraphs
        changed = old.content_hash is not None and row["content_hash"] is not None and row["content_hash"] != old.content_hash
        if changed:
            row["content_changed_on"], row["previous_paragraphs"], row["previous_replaced_on"] = today, old.paragraphs, today
        else:
            row["content_changed_on"] = old.content_changed_on
            if old.previous_replaced_on and (today - old.previous_replaced_on).days <= PREVIOUS_KEPT_DAYS:
                row["previous_paragraphs"], row["previous_replaced_on"] = old.previous_paragraphs, old.previous_replaced_on


def _schema_rows(client_id: Any, result: CrawlResult, *, snapshot_date: date) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in result.pages:
        if page.parsed is None:
            continue
        for block in page.parsed.schema_blocks:
            rows.append(
                {
                    "client_id": client_id,
                    "snapshot_date": snapshot_date,
                    "normalized_url": page.normalized_url,
                    "syntax": block.syntax,
                    "schema_type": block.schema_type,
                    "raw": block.raw,
                    "raw_text": block.raw_text,
                    "parse_error": block.parse_error,
                }
            )
    return rows


def _site_issue_rows(
    client_id: Any, result: CrawlResult, *, snapshot_date: date
) -> list[dict[str, Any]]:
    """
    Site-level findings, in the same codes the Decision Engine already reads.

    These were the only thing the SE Ranking audit supplied that the crawl did
    not — every page-level code it returns is already a field on our snapshot.
    The crawler sees all of this while planning the crawl; it simply was not
    recording it.
    """
    codes: list[tuple[str, dict[str, Any]]] = []

    if result.robots_txt_error:
        codes.append(("robots_not_accessible", {"error": result.robots_txt_error}))
    elif not result.robots_txt_found:
        codes.append(("no_robots", {}))
    elif result.robots_disallows_site:
        codes.append(("robots_disallow_crawling", {}))

    if result.sitemap_unreadable:
        # Declared and broken, which is worse than absent: something
        # references it, so crawlers are being sent to a dead address.
        codes.append(
            (
                "robots_has_errors",
                {"reason": _sitemap_failure_note(result) or "sitemap declared but unreadable"},
            )
        )
    elif not result.sitemap_urls:
        codes.append(("sitemap_missing", {}))

    # Keep DNS failures distinct from HTTP errors, timeouts, and intentional robots blocks.
    unresolved = [p.normalized_url for p in result.pages if p.status_code is None
                  and "did not resolve" in (p.fetch_error or "") and not p.blocked_by_robots]
    if unresolved:
        codes.append(("dns_unresolved", {"urls": unresolved}))

    # The sparse access record also marks a completed path-level check when
    # the crawler found no blocks. The older root-only issue is kept separately.
    if result.search_blocked is not None:
        codes.append(("ai_search_access", {
            "blocked": result.search_blocked,
            "unknown": result.search_unknown,
            "hit_page_limit": result.hit_page_limit,
        }))
    if result.ai_crawlers_blocked:
        codes.append(
            ("ai_crawlers_blocked", {"agents": list(result.ai_crawlers_blocked)})
        )

    return [
        {
            "client_id": client_id,
            "source": CRAWL_SOURCE_FIRST_PARTY,
            "snapshot_date": snapshot_date,
            "issue_code": code,
            "normalized_url": None,
            "severity": None,
            "raw": raw,
        }
        for code, raw in codes
    ]


def _link_rows(client_id: Any, result: CrawlResult, *, snapshot_date: date) -> list[dict[str, Any]]:
    """
    The link graph, editorial edges first so the cap never discards the ones
    worth having.
    """
    ordered = sorted(result.links, key=lambda e: e.is_template)
    return [
        {
            "client_id": client_id,
            "source": CRAWL_SOURCE_FIRST_PARTY,
            "snapshot_date": snapshot_date,
            "from_url": edge.from_url,
            "to_url": edge.to_url,
            "anchor_text": edge.anchor or None,
            "in_content": edge.in_content,
            "is_template": edge.is_template,
            "occurrences": edge.occurrences,
        }
        for edge in ordered[:MAX_STORED_LINKS]
    ]


def _chunked(rows: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def _upsert_watermark(db: Session, client_id: Any, through: date, status: ValidationStatus) -> None:
    row = (
        db.query(DataWatermark)
        .filter(DataWatermark.client_id == client_id, DataWatermark.source == WATERMARK_SOURCE)
        .one_or_none()
    )
    now = datetime.now(timezone.utc)
    if row is None:
        db.add(
            DataWatermark(
                client_id=client_id,
                source=WATERMARK_SOURCE,
                fact_through_date=through,
                last_successful_sync_at=now if status == ValidationStatus.PASSED else None,
                validation_status=status,
            )
        )
    else:
        row.fact_through_date = through
        row.validation_status = status
        if status == ValidationStatus.PASSED:
            row.last_successful_sync_at = now
    db.commit()


def run_site_crawl_job(db: Session, job: SyncJob) -> SyncJob:
    try:
        client = db.query(Client).filter(Client.id == job.client_id).one_or_none()
        if client is None:
            raise RuntimeError("Client not found")
        if not (client.domain or "").strip():
            raise RuntimeError("Client has no domain set")

        params = job.params_json or {}
        try:
            requested = int(params.get("page_limit") or 0) or None
        except (TypeError, ValueError):
            requested = None
        # The client's setting is the ceiling; a job may ask for less but not
        # more. This is the boundary that actually spends time on someone's site.
        ceiling = page_limit_for(client.crawl_page_limit)
        limit = min(page_limit_for(requested), ceiling) if requested else ceiling

        job.status = SyncJobStatus.FETCHING
        db.commit()

        scope_note = f"{client.domain}{client.path_prefix or ''}"
        extra_hosts = _hosts_from_search_console(db, client)
        domain = client.domain
        sitemap_url = (client.sitemap_url or "").strip() or None
        path_prefix = (client.path_prefix or "").strip() or None
        # The crawl takes minutes. A transaction left open across it holds a lock on the
        # tables it read (a migration waited on one for half an hour), so end it first.
        db.commit()
        logger.info(
            "Crawling %s (limit=%d)%s",
            scope_note,
            limit,
            f" plus {', '.join(extra_hosts)}" if extra_hosts else "",
        )
        result = asyncio.run(
            crawl_site(
                domain,
                page_limit=limit,
                sitemap_url=sitemap_url,
                path_prefix=path_prefix,
                extra_hosts=extra_hosts,
            )
        )
        job.records_fetched = len(result.pages)

        if not result.pages:
            raise RuntimeError(f"Crawl of {client.domain} returned no pages")

        # A crawl that fetched nothing must not replace a good one. robots.txt
        # flipping to Disallow, or the site going down, would otherwise publish
        # every page as status-less and non-indexable — wiping real data and
        # turning one true finding into a page-by-page flood of false ones.
        # The site-level issue is still recorded, so the engine reports the
        # cause at its proper severity.
        fetched = [page for page in result.pages if page.status_code is not None]
        # A crawl that fetched something but nothing usable is the same
        # failure wearing a status code. Aquaman's host answers a few
        # requests and then serves a challenge page: 3 pages, 0 indexable,
        # no sitemap — recorded as a clean success, which replaced 148 real
        # pages and 2,507 schema blocks with five rows. The engine then
        # reported a site with no content as if that were the finding.
        #
        # Nothing indexable is categorically a failed crawl rather than a
        # small site: a site with no indexable page has nothing for the
        # engine to act on either way, so keeping the previous crawl costs
        # nothing and losing it costs everything.
        indexable_now = sum(1 for page in result.pages if page.indexable)
        indexable_before = (
            db.query(func.count(FactCrawlPageSnapshot.id))
            .filter(
                FactCrawlPageSnapshot.client_id == job.client_id,
                FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY,
                FactCrawlPageSnapshot.indexable.is_(True),
            )
            .scalar()
            or 0
        )
        collapsed = indexable_now == 0 and indexable_before > 0
        # Being turned away is knowably incomplete. The guards above catch a
        # crawl that came back with nothing; this catches the one that came
        # back with less, which is how nine clients ended up with a single
        # page in their latest crawl while the one before had five hundred.
        #
        # No ratio to tune: if the server refused us pages *and* we finished
        # with fewer indexable pages than we already had, this crawl is worse
        # than the one it would replace. Throttled but still ahead is an
        # improvement, and is kept.
        throttled_short = result.rate_limited_pages > 0 and indexable_now < indexable_before
        # The host decided we are a bot and said so. Caught on first contact: the
        # guards above only noticed it for a client that already had a good
        # crawl to lose, so a first crawl recorded the challenge page as a
        # one-page site.
        challenged = result.challenged_pages > 0 and indexable_now < max(indexable_before, 1)
        if not fetched or collapsed or throttled_short or challenged:
            blocked = sum(1 for page in result.pages if page.blocked_by_robots)
            reason = (
                f"{client.domain} turned the crawler away with {result.challenged_by}. "
                f"Ask the host to allow it ({USER_AGENT.split(' ')[0]}, from this "
                "service's address) — the crawler will not try to get past a captcha"
                if challenged
                else "robots.txt disallows crawling"
                if blocked
                else f"nothing indexable came back, where the last crawl had {indexable_before}"
                if collapsed
                else (
                    f"{client.domain} rate limited the crawl: "
                    f"{result.rate_limited_pages} pages turned away and only "
                    f"{indexable_now} indexable came back, where the last crawl "
                    f"had {indexable_before}"
                )
                if throttled_short
                else (
                    f"{client.domain} refused the crawler (HTTP 401 or 403). "
                    f"Ask the host to allow it "
                    f"({USER_AGENT.split(' ')[0]}, from this service's address)"
                )
                if result.refused_pages
                else "no page could be fetched"
            )
            db.query(FactCrawlPageIssue).filter(
                FactCrawlPageIssue.client_id == job.client_id,
                FactCrawlPageIssue.source == CRAWL_SOURCE_FIRST_PARTY,
                FactCrawlPageIssue.issue_code != "ai_search_access",
            ).delete(synchronize_session=False)
            # Never attach an incomplete path sample to the previous crawl.
            issue_rows = [row for row in _site_issue_rows(job.client_id, result, snapshot_date=date.today())
                          if row["issue_code"] != "ai_search_access"]
            if issue_rows:
                db.execute(insert(FactCrawlPageIssue).values(issue_rows))
            job.records_written = len(issue_rows)
            job.validation_status = ValidationStatus.FAILED
            job.status = SyncJobStatus.PARTIAL
            job.completed_at = datetime.now(timezone.utc)
            job.error_message = (
                f"{client.domain}: {reason} — kept the previous crawl rather than "
                f"replacing it with {len(result.pages)} unreadable pages"
            )
            db.commit()
            logger.warning("Crawl of %s blocked: %s", client.domain, reason)
            return job

        job.status = SyncJobStatus.NORMALIZING
        db.commit()

        snapshot_date = date.today()
        rows = _snapshot_rows(job.client_id, result, snapshot_date=snapshot_date)
        before = {
            r.normalized_url: r
            for r in db.query(
                FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.content_hash, FactCrawlPageSnapshot.paragraphs,
                FactCrawlPageSnapshot.content_changed_on, FactCrawlPageSnapshot.previous_paragraphs, FactCrawlPageSnapshot.previous_replaced_on,
            ).filter(FactCrawlPageSnapshot.client_id == job.client_id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY)
        }
        carry_changes(rows, before, today=snapshot_date)
        # A full replacement per crawl: a page removed from the site has to
        # disappear, or the engine keeps reporting on URLs that no longer exist.
        db.query(FactCrawlPageSnapshot).filter(
            FactCrawlPageSnapshot.client_id == job.client_id,
            FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY,
        ).delete(synchronize_session=False)
        for batch in _chunked(rows, UPSERT_BATCH_SIZE):
            db.execute(insert(FactCrawlPageSnapshot).values(batch))
        # Vectors of paragraphs no page holds any more go with them. New ones are worked out when links are next suggested.
        from app.services import paragraph_vectors

        paragraph_vectors.prune(db, job.client_id, {paragraph_vectors.text_hash(p["text"]) for r in rows for p in (r["paragraphs"] or [])})

        # Schema is a full replacement per crawl: a block removed from a page
        # has to disappear, and there is no stable key to upsert a block on.
        db.query(FactCrawlPageSchema).filter(
            FactCrawlPageSchema.client_id == job.client_id
        ).delete(synchronize_session=False)
        schema_rows = _schema_rows(job.client_id, result, snapshot_date=snapshot_date)
        for batch in _chunked(schema_rows, UPSERT_BATCH_SIZE):
            db.execute(insert(FactCrawlPageSchema).values(batch))

        db.query(FactCrawlInternalLink).filter(
            FactCrawlInternalLink.client_id == job.client_id,
            FactCrawlInternalLink.source == CRAWL_SOURCE_FIRST_PARTY,
        ).delete(synchronize_session=False)
        link_rows = _link_rows(job.client_id, result, snapshot_date=snapshot_date)
        for batch in _chunked(link_rows, UPSERT_BATCH_SIZE):
            db.execute(insert(FactCrawlInternalLink).values(batch))

        db.query(FactCrawlPageIssue).filter(
            FactCrawlPageIssue.client_id == job.client_id,
            FactCrawlPageIssue.source == CRAWL_SOURCE_FIRST_PARTY,
        ).delete(synchronize_session=False)
        issue_rows = _site_issue_rows(job.client_id, result, snapshot_date=snapshot_date)
        if issue_rows:
            db.execute(insert(FactCrawlPageIssue).values(issue_rows))

        job.records_written = len(rows) + len(schema_rows) + len(issue_rows) + len(link_rows)
        job.fact_watermark = snapshot_date
        job.validation_status = ValidationStatus.PASSED
        job.status = SyncJobStatus.SUCCESSFUL
        job.completed_at = datetime.now(timezone.utc)
        pages_with_schema = len({row["normalized_url"] for row in schema_rows})
        if result.sitemap_urls:
            where = result.sitemap_location or "robots.txt"
            sitemap_note = f"sitemap {len(result.sitemap_urls)} URLs via {where}"
        elif result.sitemap_unreadable:
            sitemap_note = _sitemap_failure_note(result) or "sitemap declared but unreadable"
        else:
            sitemap_note = "no sitemap found"
        job.error_message = (
            f"Crawled {len(result.pages)} pages "
            f"({sum(1 for p in result.pages if p.indexable)} indexable), "
            f"{len(schema_rows)} schema blocks on {pages_with_schema} pages, "
            f"{sum(1 for r in link_rows if not r['is_template'])} editorial links, "
            f"{sitemap_note}"
            + (f"; stopped at the {limit}-page limit" if result.hit_page_limit else "")
        )
        db.commit()

        _upsert_watermark(db, job.client_id, snapshot_date, ValidationStatus.PASSED)
        try:
            # Keep this month's site health scores: the crawl is replaced on every run, so the score is written now.
            from app.services import site_health

            site_health.record(db, client)
        except Exception:  # noqa: BLE001 - a scoring problem must never fail a finished crawl
            db.rollback()
            logger.exception("Site health scores were not recorded for %s", client.domain)
        logger.info(
            "Crawl %s: pages=%d schema_blocks=%d sitemap_urls=%d sitemap_at=%s hit_limit=%s",
            client.domain,
            len(result.pages),
            len(schema_rows),
            len(result.sitemap_urls),
            result.sitemap_location or ("robots.txt" if result.sitemap_urls else "none"),
            result.hit_page_limit,
        )
        return job

    except Exception as exc:  # noqa: BLE001 — durable job failure boundary
        job_id = job.id
        message = str(exc)[:2000]
        db.rollback()
        job = db.get(SyncJob, job_id)
        if job is None:
            raise
        job.status = SyncJobStatus.FAILED
        job.validation_status = ValidationStatus.FAILED
        job.error_message = message
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        return job
