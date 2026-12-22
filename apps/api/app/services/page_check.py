"""Check one page now: read a single page of the client's site without crawling the rest.

For a page launched or changed since the last site crawl. The page is fetched and parsed with the crawler's own
code, under the crawler's own name and rules, and the result is kept in `page_checks`, apart from the crawl: the
crawl is a dated picture of the whole site and the month's scores stand on it, so one page read today is not mixed in.

Every reading is one of four states. `clean` and `problem` were read from the page. `info` is a fact with no
judgment. `unknown` was not read, and says why: a reading that could not be taken is never shown as a failure,
and no number is shown that the read does not support. What only arrives with time (Search Console, AI answers,
links from other pages) is reported from what the tool already holds, or named as not there yet.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.urls import normalize_path_prefix, normalize_url, url_in_scope
from app.ingestion.crawler import fetch as crawler
from app.ingestion.crawler.eligibility import expected_noindex, metadata_candidate, validated_alias
from app.ingestion.crawler.fetch import BOT_NAME, SITEMAP_CANDIDATES, USER_AGENT, CrawledPage, RobotsUnreachable
from app.ingestion.crawler.identity import crawl_key, request_key
from app.ingestion.crawler.safe_http import PublicOnlyTransport
from app.models.client import Client
from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink, FactCrawlPageSchema, FactCrawlPageSnapshot
from app.models.gsc import FactGscPage
from app.models.llm_visibility import LlmResponse
from app.models.page_check import PageCheck
from app.services import geo_readiness, schema_audit, site_health

#: How long the page itself, and then the sitemap, may take before the check answers without them.
PAGE_SECONDS = 20.0
SITEMAP_SECONDS = 12.0
SITEMAP_BUDGET = 50_000
#: The broken-link test: how many of the page's own links are tried, how many at once, and how long in all.
LINKS_TESTED = 150
LINK_WORKERS = 6
LINK_SECONDS = 20.0
#: An answer that is about who asked, not about the page: such a link is left untested, not called broken.
LINK_REFUSALS = (401, 403, 429)
GSC_DAYS = 90
RECENT_LIMIT = 25


class NotThisSite(ValueError):
    """The address is not a page of this client's site, so it is not read."""


def _day(d: date) -> str:
    return f"{d.day} {d.strftime('%b %Y')}"


def validate(client: Client, raw: str) -> str:
    """The address to fetch, or NotThisSite. Only the client's own site, and only its folder when it has one."""
    text = (raw or "").strip()
    if text.startswith("/"):
        text = f"https://{(client.domain or '').strip().split('/')[0]}{text}"
    elif "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise NotThisSite("That is not a web address.")
    apex = urlsplit(crawler._start_url(client.domain)).hostname or ""
    if not crawler._same_site(apex, parts.hostname):
        raise NotThisSite("That page is not on this client's website, so it is not read.")
    scope = normalize_path_prefix(client.path_prefix)
    if not url_in_scope(normalize_url(text), scope):
        raise NotThisSite(f"That page is outside this client's part of the site ({scope}), so it is not read.")
    return text.split("#", 1)[0]


# ── the read ──────────────────────────────────────────────────────────────────


async def _test_links(client: httpx.AsyncClient, policies: crawler._RobotsCache, targets: list[str], own: str) -> dict[str, Any]:
    """Ask for each page this page links to, and note which are broken. Only the status is read, never the body.

    A link robots.txt closes to our reader, one the host refuses by name, and one that does not answer in time are left
    untested: none of those says the page behind it is broken.
    """
    me = request_key(own)
    by_key = {}
    for target in targets:
        key = request_key(target)
        if key and key != me:
            by_key.setdefault(key, target.split("#", 1)[0])
    found = list(by_key.values())
    answers: dict[str, int] = {}
    gate = asyncio.Semaphore(LINK_WORKERS)

    async def one(target: str) -> None:
        async with gate:
            current = target
            visited = set()
            try:
                for _ in range(crawler.MAX_REDIRECT_HOPS + 1):
                    parts = urlsplit(current)
                    if current in visited or parts.scheme not in ("https", "http") or not crawler._same_site(urlsplit(own).hostname or "", parts.hostname or ""):
                        return
                    visited.add(current)
                    robots = await policies.get(current)
                    if policies.unknown(current) or (robots is not None and not robots.can_fetch(BOT_NAME, current)):
                        return
                    async with client.stream("GET", current) as response:
                        if not 300 <= response.status_code < 400:
                            if not crawler.challenge_reason(response.status_code, response.headers):
                                answers[target] = response.status_code
                            return
                        if not response.headers.get("location"):
                            return
                        current = urljoin(current, response.headers["location"]).split("#", 1)[0]
            except (httpx.HTTPError, httpx.InvalidURL, ValueError):
                return

    try:
        await asyncio.wait_for(asyncio.gather(*(one(t) for t in found[:LINKS_TESTED])), LINK_SECONDS)
    except asyncio.TimeoutError:
        pass
    tested = {t: code for t, code in answers.items() if code not in LINK_REFUSALS}
    return {"found": len(found), "tested": len(tested), "broken": sorted(t for t, code in tested.items() if code >= 400)}


async def _read(url: str, *, sitemap_url: str | None, path_prefix: str | None, transport: httpx.AsyncBaseTransport | None) -> dict[str, Any]:
    """Fetch robots.txt, the page and the sitemap. Nothing here touches the database."""
    root = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}/"
    host = urlsplit(url).hostname or ""
    out: dict[str, Any] = {"robots": "missing", "robots_error": None, "ai_blocked": None, "page": None, "page_error": None, "sitemap": "unread", "sitemap_note": None, "sitemap_count": 0, "links": None}
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        timeout=crawler.REQUEST_TIMEOUT,
        follow_redirects=False,
        transport=transport or PublicOnlyTransport(),
    ) as client:
        robots, declared = None, []
        try:
            robots, declared = await asyncio.wait_for(crawler._load_robots(client, root), PAGE_SECONDS)
            out["robots"] = "found" if robots is not None else "missing"
        except (RobotsUnreachable, asyncio.TimeoutError) as exc:
            out["robots"], out["robots_error"] = "unreadable", str(exc)[:200] or "it took too long to answer"
        policies = crawler._RobotsCache(client, root, robots, out["robots"] == "unreadable")

        try:
            out["page"] = await asyncio.wait_for(crawler._fetch_page_once(client, url, robots, None, policies=policies), PAGE_SECONDS)
        except asyncio.TimeoutError:
            out["page_error"] = "The page took too long to answer."
        fetched: CrawledPage | None = out["page"]
        if fetched is not None and fetched.parsed is not None and 200 <= (fetched.status_code or 0) < 300:
            policy = await policies.get(fetched.raw_url)
            if not policies.unknown(fetched.raw_url):
                out["ai_blocked"] = [bot for bot in crawler.SEARCH_BOTS if policy is not None and not policy.can_fetch(bot, fetched.raw_url)]
            out["links"] = await _test_links(client, policies, [urljoin(url, link.target) for link in fetched.parsed.internal_links if link.target], url)

        locations = ([sitemap_url] if sitemap_url else []) + list(declared)
        failures: list[tuple[str, str]] = []
        scope = normalize_path_prefix(path_prefix)

        async def sitemaps() -> dict[str, Any]:
            found = await crawler._load_sitemap_urls(client, locations, host=host, budget=SITEMAP_BUDGET, scope=scope, failures=failures) if locations else {}
            if not found:
                for candidate in SITEMAP_CANDIDATES:
                    found = await crawler._load_sitemap_urls(client, [urljoin(root, candidate)], host=host, budget=SITEMAP_BUDGET, scope=scope)
                    if found:
                        break
            return found

        try:
            listed = await asyncio.wait_for(sitemaps(), SITEMAP_SECONDS)
        except asyncio.TimeoutError:
            out["sitemap_note"] = "The sitemap took too long to read."
            return out
        out["sitemap_count"] = len(listed)
        if not listed:
            out["sitemap"] = "none"
            if locations and failures:
                out["sitemap_note"] = f"The sitemap declared at {failures[0][0]} {failures[0][1]}."
        elif len(listed) >= SITEMAP_BUDGET and crawl_key(url) not in listed:
            out["sitemap_note"] = f"The sitemap lists more than {SITEMAP_BUDGET:,} pages and was not read to the end."
        else:
            out["sitemap"] = "listed" if crawl_key(url) in listed else "not_listed"
    return out


# ── the readings ──────────────────────────────────────────────────────────────


def _check(group: str, key: str, label: str, state: str, detail: str, fix: str | None = None, value: Any = None) -> dict[str, Any]:
    return {"group": group, "key": key, "label": label, "state": state, "detail": detail, "fix": fix, "value": value}


def _not_read_reason(read: dict[str, Any]) -> str | None:
    """Why nothing on the page was read, or None when it was."""
    if read["page_error"]:
        return read["page_error"]
    page: CrawledPage = read["page"]
    if page.blocked_by_robots:
        return f"robots.txt tells our reader ({BOT_NAME}) not to fetch this page, so it was not fetched."
    if page.challenged_by:
        return f"The host turned our reader away with {page.challenged_by}. The page was not read, and the reader will not try to get past a captcha."
    if page.rate_limited:
        return "The host asked our reader to slow down and did not serve the page. Try again in a few minutes."
    if page.refused_status and page.parsed is None:
        return f"The host refused our reader (HTTP {page.refused_status}). Ask the host to allow {BOT_NAME}."
    if page.fetch_error:
        return f"The page could not be fetched ({page.fetch_error})."
    if page.status_code is None:
        return "The page did not answer."
    return None


def _metadata_peers(db: Session, client: Client, own: str, page: CrawledPage) -> tuple[bool, list]:
    """Compare with eligible pages only, using the fresh read for this URL."""
    parsed = page.parsed
    assert parsed is not None
    snapshot = FactCrawlPageSnapshot
    canonical = parsed.canonical_url
    matches = [
        func.lower(func.trim(column)) == value.strip().lower()
        for column, value in ((snapshot.title, parsed.title), (snapshot.description, parsed.description))
        if value and value.strip()
    ]
    if not matches:
        return False, []
    pages = {
        row.normalized_url: row for row in db.query(
            snapshot.normalized_url, snapshot.indexable, snapshot.status_code, snapshot.canonical_url,
            snapshot.soft_404, snapshot.blocked_by_robots, snapshot.title, snapshot.description,
        ).filter(
            snapshot.client_id == client.id, snapshot.source == CRAWL_SOURCE_FIRST_PARTY,
            snapshot.normalized_url != own, snapshot.indexable.is_(True), or_(*matches),
            snapshot.status_code == 200, snapshot.soft_404.is_(False), snapshot.blocked_by_robots.is_(False),
        )
    }
    pages[own] = SimpleNamespace(
        normalized_url=own, indexable=page.indexable, status_code=page.status_code, canonical_url=canonical,
        soft_404=parsed.says_not_found, blocked_by_robots=page.blocked_by_robots,
        title=parsed.title, description=parsed.description,
    )
    alias = page.indexable and validated_alias(own, canonical, pages)
    peers = [row for url, row in pages.items() if url != own and metadata_candidate(url)
             and not validated_alias(url, row.canonical_url, pages)]
    return alias, peers


def _page_checks(db: Session, client: Client, url: str, read: dict[str, Any], crawl_date: date | None) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
    """The SEO and GEO readings of a page that was fetched: (checks, facts, schema audit, markup blocks)."""
    page: CrawledPage = read["page"]
    parsed = page.parsed
    status = page.status_code or 0
    ok = 200 <= status < 300
    checks: list[dict[str, Any]] = []
    in_crawl_words = f"the crawl of {_day(crawl_date)}" if crawl_date else "the site crawl"

    # SEO
    if ok:
        checks.append(_check("seo", "status", "Page answers", "clean", f"The page answers normally (HTTP {status}).", value=status))
    elif 300 <= status < 400:
        checks.append(_check("seo", "status", "Page answers", "problem", f"The address redirects (HTTP {status}) to {page.redirect_url}.", "Link to and list the address the page lives at now.", status))
    else:
        checks.append(_check("seo", "status", "Page answers", "problem", f"The page is broken (HTTP {status}).", "Restore the page, or redirect the address to the closest live page.", status))
    if page.redirect_count > 1:
        checks.append(_check("seo", "redirects", "Redirect chains", "problem", f"The address passes through {page.redirect_count} redirects.", "Point the first address straight at the last one.", page.redirect_count))
    elif ok:
        checks.append(_check("seo", "redirects", "Redirect chains", "clean", "No redirect chain."))

    facts: dict[str, Any] = {"status_code": page.status_code, "redirect_url": page.redirect_url, "redirect_count": page.redirect_count, "is_page": page.is_page}
    if 300 <= status < 400:
        # The address hands visitors to another page. What is there belongs to that page, so it is not read as this one's.
        checks.append(_check("seo", "content", "Page content", "unknown", f"This address redirects, so it has no content of its own. Check {page.redirect_url} to read the page it leads to."))
        return checks, facts, None, []
    if parsed is None:
        if ok and not page.is_page:
            checks.append(_check("seo", "content", "Page content", "unknown", "The address serves a file, not a web page, so there is nothing on it to read."))
        elif ok:
            checks.append(_check("seo", "content", "Page content", "unknown", "The page answered but its content could not be read."))
        return checks, facts, None, []

    title, description = (parsed.title or "").strip(), (parsed.description or "").strip()
    if parsed.says_not_found:
        checks.append(_check("seo", "soft_404", "Says not found", "problem", "The page answers normally but its text says it was not found.", "Return a real 404 for missing pages, or restore the content."))
    own = crawl_key(url)
    alias, peers = _metadata_peers(db, client, own, page)
    intentional = parsed.meta_noindex and expected_noindex(own)
    skip_metadata = alias or intentional or not metadata_candidate(own)
    if intentional:
        checks.append(_check("seo", "indexation", "Open to search engines", "info",
                             "This utility or archive page requests noindex. Confirm the intent before changing it.", value=False))
    elif alias:
        checks.append(_check("seo", "indexation", "Open to search engines", "info",
                             "This address identifies another page as the preferred search result.", value=False))
    elif parsed.meta_noindex:
        said = "; ".join(f"{s.get('source')}: {s.get('value')}" for s in parsed.robots_sources) or (parsed.robots or "noindex")
        checks.append(_check("seo", "indexation", "Open to search engines", "problem", f"The page asks not to be indexed ({said}).", "Remove the noindex if this page should show in search.", False))
    else:
        checks.append(_check("seo", "indexation", "Open to search engines", "clean", "Nothing on the page or in robots.txt keeps it out of search.", value=True))

    if not parsed.canonical_url:
        checks.append(_check("seo", "canonical", "Canonical", "info", "The page has no canonical tag."))
    elif crawl_key(parsed.canonical_raw or parsed.canonical_url) == own:
        checks.append(_check("seo", "canonical", "Canonical", "clean", "The canonical tag points at this page.", value=parsed.canonical_raw or parsed.canonical_url))
    elif alias:
        checks.append(_check("seo", "canonical", "Canonical", "info",
                             f"The preferred page was verified against {in_crawl_words}.", value=parsed.canonical_raw or parsed.canonical_url))
    else:
        checks.append(_check("seo", "canonical", "Canonical", "problem", f"The canonical tag points at another page: {parsed.canonical_raw or parsed.canonical_url}.",
                             "Point the canonical at this page, unless the other page is meant to rank in its place.", parsed.canonical_raw or parsed.canonical_url))

    for key, label, text, missing_fix, shared_fix in (
        ("title", "Page title", title, "Write a title of about 55 to 62 characters that names what the page is.", "Give this page a title of its own."),
        ("description", "Meta description", description, "Write a description of 140 to 155 characters that says what the page offers.", "Give this page a description of its own."),
    ):
        noun = "title" if key == "title" else "meta description"
        if skip_metadata:
            checks.append(_check("seo", key, label, "info", "Metadata is not scored separately for this address.", value=text))
            continue
        if not text:
            checks.append(_check("seo", key, label, "problem", f"The page has no {noun}.", missing_fix))
            continue
        shared = [p.normalized_url for p in peers if (getattr(p, key) or "").strip().lower() == text.lower()]
        if shared:
            checks.append(_check("seo", key, label, "problem", f"The {noun} is also used by {shared[0]}" + (f" and {len(shared) - 1} more in {in_crawl_words}." if len(shared) > 1 else f" in {in_crawl_words}."), shared_fix, text))
        else:
            checks.append(_check("seo", key, label, "clean", f"{len(text)} characters" + (f", and no page in {in_crawl_words} shares it." if crawl_date else "."), value=text))

    if page.blocked_resources:
        checks.append(_check("seo", "blocked_resources", "Scripts and styles", "problem", f"robots.txt blocks {page.blocked_resources} of the scripts or stylesheets this page loads, so Google renders it without them.",
                             "Allow the page's scripts and stylesheets in robots.txt.", page.blocked_resources))

    sitemap = read["sitemap"]
    if sitemap == "listed":
        checks.append(_check("seo", "sitemap", "In the sitemap", "clean", "The sitemap lists this page.", value=True))
    elif sitemap == "not_listed" and skip_metadata:
        checks.append(_check("seo", "sitemap", "In the sitemap", "info", "This address is omitted from the sitemap.", value=False))
    elif sitemap == "not_listed":
        checks.append(_check("seo", "sitemap", "In the sitemap", "problem", f"The sitemap lists {read['sitemap_count']:,} pages and this is not one of them.", "Add the page to the sitemap so search engines find it.", False))
    elif sitemap == "none":
        checks.append(_check("seo", "sitemap", "In the sitemap", "problem", read["sitemap_note"] or "No sitemap was found for the site.", "Publish a sitemap and list this page in it.", False))
    else:
        checks.append(_check("seo", "sitemap", "In the sitemap", "unknown", (read["sitemap_note"] or "The sitemap was not read.") + " Whether it lists this page is not known."))

    links = read.get("links")
    if links is None or (links["found"] and not links["tested"]):
        checks.append(_check("seo", "links", "Links to broken pages", "unknown", "The pages this page links to could not be tested, so whether any is broken is not known."))
    elif not links["found"]:
        checks.append(_check("seo", "links", "Links to broken pages", "info", "The page links to no other page on the site.", value=0))
    else:
        of = f"{links['tested']} of the {links['found']}" if links["tested"] < links["found"] else f"all {links['tested']}"
        if links["broken"]:
            n = len(links["broken"])
            shown = ", ".join(links["broken"][:5]) + (f" and {n - 5} more" if n > 5 else "")
            checks.append(_check("seo", "links", "Links to broken pages", "problem", f"{n} of the {links['tested']} links tested on this page {'points' if n == 1 else 'point'} at a broken page: {shown}.",
                                 "Point each link at a live page, or remove it.", links["broken"]))
        else:
            checks.append(_check("seo", "links", "Links to broken pages", "clean", f"Tested {of} pages this page links to on the site, and none is broken.", value=0))

    # GEO
    blocks = [{"syntax": b.syntax, "schema_type": b.schema_type, "raw": b.raw, "parse_error": b.parse_error} for b in parsed.schema_blocks]
    evidence = geo_readiness.Page(
        own, title, description, [asdict(section) for section in parsed.sections],
        any(link.in_content and crawl_key(link.target) != own for link in parsed.internal_links),
    )
    for block in parsed.schema_blocks:
        evidence.add_markup(block)
    broken = evidence.errors
    audit = schema_audit.audit_page(own, title or None, evidence.blocks, evidence.micro)
    read["geo_signals"] = geo_readiness.page_signals(evidence, read["ai_blocked"], audit)
    schema = {k: audit[k] for k in ("page_type", "present", "missing_required", "missing_recommended", "corrections", "score")}
    schema["unreadable_blocks"] = broken
    if not audit["present"]:
        detail = f"The page has {broken} structured data block{'s' if broken != 1 else ''} that cannot be read." if broken else "The page has no typed structured data."
        checks.append(_check("geo", "schema", "Structured data", "problem", detail, "Add JSON-LD markup for what the page is (Product, Article or Organization) so search and AI can read it."))
    elif audit["missing_required"] or broken or audit["corrections"]:
        parts = ([f"missing for a {audit['page_type']} page: {', '.join(audit['missing_required'])}"] if audit["missing_required"] else []) + ([f"{broken} block{'s' if broken != 1 else ''} cannot be read"] if broken else [])
        if audit["corrections"]:
            parts.append(f"{len(audit['corrections'])} validation findings")
        checks.append(_check("geo", "schema", "Structured data", "problem", f"Has {', '.join(audit['present'])}; {'; '.join(parts)}.", "Open the page in Machine readability to see what to add or correct.", audit["present"]))
    else:
        checks.append(_check("geo", "schema", "Structured data", "clean", f"Has {', '.join(audit['present'])}.", value=audit["present"]))

    types = {str(t).lower() for t in audit["present"]}
    questions = list(parsed.faq_questions)
    if "faqpage" in types:
        checks.append(_check("geo", "faq", "FAQ markup", "clean", "The page carries FAQPage markup."))
    elif questions:
        checks.append(_check("geo", "faq", "FAQ markup", "info", "Question headings can be useful without FAQ markup.", value=len(questions)))
    else:
        checks.append(_check("geo", "faq", "FAQ markup", "info", "The page has no FAQ markup and no headings that read as questions."))

    for sig in read["geo_signals"]:
        if sig["key"] == "schema":
            continue  # Detailed validation above.
        key = "contextual_links" if sig["key"] == "links" else sig["key"]
        items = sig["items"]
        state = "unknown" if not sig["measured"] else "problem" if items else "clean"
        detail = " ".join(i["problem"] for i in items) or sig["note"]
        if key == "crawler" and not sig["measured"]:
            detail = "Robots rules could not be read, so AI search access is unknown."
        elif key == "trust" and not sig["measured"]:
            state, detail = "info", "Authorship and source checks apply to articles and documentation."
        checks.append(_check("geo", key, sig["label"], state, detail,
                             " ".join(i["fix"] for i in items) or None, sig["detail"].get("blocked")))

    if parsed.content_updated_on:
        checks.append(_check("geo", "updated", "Last updated", "info", f"The page says it was last updated on {_day(parsed.content_updated_on)} (from its {parsed.content_updated_source}).", value=parsed.content_updated_on.isoformat()))
    else:
        checks.append(_check("geo", "updated", "Last updated", "info", "The page carries no date saying when it was last updated."))

    facts.update({
        "title": title, "description": description, "h1": (parsed.h1 or "").strip(), "word_count": parsed.word_count, "canonical_url": parsed.canonical_url,
        "robots": parsed.robots, "indexable": page.indexable and not alias, "headings": len(parsed.sections), "questions": questions[:20], "links_out": len({link.target for link in parsed.internal_links}),
        "conversion_elements": parsed.conversion_elements, "schema_types": audit["present"],
    })
    return checks, facts, schema, blocks


def _inbound(db: Session, client: Client, url: str, crawl_date: date | None, in_crawl: bool, indexable: bool) -> dict[str, Any]:
    if crawl_date is None:
        return _check("seo", "inbound", "Links from other pages", "unknown", "The site has not been crawled, so which pages link here is not known.")
    total, editorial = db.query(func.count(), func.count().filter(FactCrawlInternalLink.is_template.is_(False))).filter(
        FactCrawlInternalLink.client_id == client.id, FactCrawlInternalLink.source == CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink.to_url == url,
        FactCrawlInternalLink.from_url != url).one()
    if total:
        return _check("seo", "inbound", "Links from other pages", "info",
                      f"{total} page{'s' if total != 1 else ''} linked here in the crawl of {_day(crawl_date)} ({editorial} outside menus and footers). Links added since are not known until the next crawl.", value=total)
    if in_crawl and (not indexable or not metadata_candidate(url)):
        return _check("seo", "inbound", "Links from other pages", "info", "No other page linked here in the last crawl.", value=0)
    if in_crawl:
        return _check("seo", "inbound", "Links from other pages", "problem", f"No page linked here in the crawl of {_day(crawl_date)}. Links added since are not known until the next crawl.", "Link to this page from related pages.", 0)
    return _check("seo", "inbound", "Links from other pages", "unknown", f"No page linked here in the crawl of {_day(crawl_date)}, which did not find this page. Links added since are not known until the next crawl.")


def _waiting(db: Session, client: Client, url: str) -> list[dict[str, Any]]:
    """What only arrives with time, from what the tool already holds. A figure only where there is one."""
    newest = db.query(func.max(FactGscPage.date)).filter(FactGscPage.client_id == client.id).scalar()
    out: list[dict[str, Any]] = []
    if newest is None:
        out.append({"key": "search_console", "label": "Search Console", "has_data": False, "detail": "No Search Console data is held for this client."})
    else:
        since = date.fromordinal(newest.toordinal() - GSC_DAYS)
        clicks, impressions = db.query(func.coalesce(func.sum(FactGscPage.clicks), 0), func.coalesce(func.sum(FactGscPage.impressions), 0)).filter(
            FactGscPage.client_id == client.id, FactGscPage.normalized_url == normalize_url(url), FactGscPage.date > since).one()
        if impressions:
            out.append({"key": "search_console", "label": "Search Console", "has_data": True, "detail": f"Shown {int(impressions):,} times and clicked {int(clicks):,} times in Google in the {GSC_DAYS} days to {_day(newest)}."})
        else:
            out.append({"key": "search_console", "label": "Search Console", "has_data": False,
                        "detail": f"No Search Console data for this page yet (data runs to {_day(newest)}). Impressions, clicks and position appear once Google shows the page."})
    cited = answered = 0
    for (urls,) in db.query(LlmResponse.cited_urls).filter(LlmResponse.client_id == client.id, LlmResponse.cited_urls.isnot(None)):
        answered += 1
        cited += any(crawl_key(u or "") == url for u in urls or [])
    if cited:
        out.append({"key": "ai_answers", "label": "AI answers", "has_data": True, "detail": f"{cited} AI answer{'s' if cited != 1 else ''} held in LLM visibility cite this page."})
    elif answered:
        out.append({"key": "ai_answers", "label": "AI answers", "has_data": False, "detail": "No AI answer has cited this page yet. Citations appear after the LLM visibility runs that follow."})
    else:
        out.append({"key": "ai_answers", "label": "AI answers", "has_data": False, "detail": "No AI answers with sources are held for this client, so whether AI cites this page is not known."})
    return out


def _changes(snap: FactCrawlPageSnapshot, crawl_types: list[str], facts: dict[str, Any]) -> list[dict[str, Any]]:
    """What reads differently now from what the crawl held, for a page that was in it."""
    pairs = [
        ("Status", snap.status_code, facts.get("status_code")),
        ("Title", (snap.title or "").strip(), facts.get("title")),
        ("Meta description", (snap.description or "").strip(), facts.get("description")),
        ("Canonical", crawl_key(snap.canonical_url or "") or None, crawl_key(facts.get("canonical_url") or "") or None),
        ("Open to search engines", "yes" if snap.indexable else "no", "yes" if facts.get("indexable") else "no"),
        ("Word count", snap.word_count, facts.get("word_count")),
        ("Structured data", ", ".join(sorted(crawl_types)) or "none", ", ".join(sorted(facts.get("schema_types") or [])) or "none"),
    ]
    return [{"field": name, "was": was, "now": now} for name, was, now in pairs if "title" in facts and was != now]


# ── the page scores ───────────────────────────────────────────────────────────

def _total(signals: list[dict[str, Any]]) -> dict[str, Any]:
    """One score from the signals that were measured, by the site audit's weights. A signal that was not measured takes no
    part: its weight is left out of the sum, as the site's GEO score does, and the screen says how many points the score stands on."""
    measured = [s for s in signals if s["score"] is not None]
    weight = sum(s["weight"] for s in measured)
    score = round(sum(s["weight"] * s["score"] for s in measured) / weight) if weight else None
    return {"score": score, "grade": site_health.grade(score) if score is not None else None, "measured_weight": weight, "total_weight": sum(s["weight"] for s in signals),
            "not_measured": [s["label"] for s in signals if s["score"] is None], "signals": signals}


def _scores(read: dict[str, Any], checks: list[dict[str, Any]], facts: dict[str, Any], crawl_date: date | None) -> dict[str, Any]:
    """The page's SEO and GEO scores, on the site audit's own weights and grades, from what this read measured."""
    state = {c["key"]: c["state"] for c in checks}
    mark = {"clean": 100, "problem": 0}
    seo_w = site_health.SEO_WEIGHTS
    title, description = bool(facts.get("title")), bool(facts.get("description"))
    readable = facts["schema_types"]
    links = read.get("links")
    lost = (40 if read["robots"] != "found" else 0) + (30 if state.get("sitemap") == "problem" else 0)

    def signal(key: str, label: str, weight: int, score: float | None, note: str) -> dict[str, Any]:
        return {"key": key, "label": label, "weight": weight, "score": None if score is None else round(score), "points": None if score is None else round(weight * score / 100, 1), "note": note}

    def shared(has: bool, key: str) -> float | None:
        # Only a crawl gives other pages to compare with, and only a page that has the tag can share it.
        return None if not has or crawl_date is None else mark.get(state.get(key))

    seo = [
        signal("errors", "Page answers", seo_w["errors"], 0 if "soft_404" in state else 100, "The page answers, and its text does not say it was not found."),
        signal("indexation", "Open to search engines", seo_w["indexation"], mark.get(state.get("indexation")), "Whether this address should appear independently in search."),
        signal("links", "Internal links to broken pages", seo_w["links"],
               None if not links or not links["tested"] else 100 * (1 - min(1.0, 10 * len(links["broken"]) / links["tested"])),
               "The site audit's rule: every tenth of this page's links that is broken takes the whole signal."),
        signal("schema", "Structured data", seo_w["schema"], 100 if readable else 0, "The page carries structured data that can be read."),
        signal("site_files", "robots.txt and sitemap", seo_w["site_files"], 100 - lost, "40 off with no readable robots.txt, 30 off when no sitemap lists this page."),
        signal("missing_titles", "Has a title", seo_w["missing_titles"], None if state.get("title") == "info" else 100 if title else 0, ""),
        signal("duplicate_titles", "Title not shared", seo_w["duplicate_titles"], shared(title, "title"), "Compared with the pages in the last site crawl."),
        signal("missing_descriptions", "Has a meta description", seo_w["missing_descriptions"], None if state.get("description") == "info" else 100 if description else 0, ""),
        signal("duplicate_descriptions", "Description not shared", seo_w["duplicate_descriptions"], shared(description, "description"), "Compared with the pages in the last site crawl."),
        signal("redirects", "No redirect chain", seo_w["redirects"], mark.get(state.get("redirects")), ""),
    ]

    geo = [signal(s["key"], s["label"], s["weight"], s["score"], s["note"]) for s in read["geo_signals"]]
    return {"seo": _total(seo), "geo": _total(geo), "why_not": None}


def _no_scores(why: str) -> dict[str, Any]:
    return {"seo": None, "geo": None, "why_not": why}


# ── run and read back ─────────────────────────────────────────────────────────


def run(db: Session, client: Client, raw_url: str, who: str, *, transport: httpx.AsyncBaseTransport | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Read the page now and keep the result. Raises NotThisSite for an address that is not this client's."""
    url = validate(client, raw_url)
    own = crawl_key(url)
    sitemap_url, path_prefix = (client.sitemap_url or "").strip() or None, (client.path_prefix or "").strip() or None
    db.commit()  # the read takes seconds: do not hold a transaction open across it
    read = asyncio.run(_read(url, sitemap_url=sitemap_url, path_prefix=path_prefix, transport=transport))
    now = now or datetime.now(timezone.utc)

    crawl_date = db.query(func.max(FactCrawlPageSnapshot.snapshot_date)).filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY).scalar()
    snap = db.query(FactCrawlPageSnapshot).filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageSnapshot.normalized_url == own).first()

    reason = _not_read_reason(read)
    checks: list[dict[str, Any]] = []
    facts: dict[str, Any] = {}
    schema: dict[str, Any] | None = None
    blocks: list[dict[str, Any]] = []
    if reason is None:
        checks, facts, schema, blocks = _page_checks(db, client, own, read, crawl_date)
        checks.append(_inbound(db, client, own, crawl_date, snap is not None, bool(facts.get("indexable"))))
    status = facts.get("status_code") or 0
    if reason is not None:
        scores = _no_scores("The page was not read, so it has no score.")
    elif "title" in facts and 200 <= status < 300:
        scores = _scores(read, checks, facts, crawl_date)
    elif 300 <= status < 400:
        scores = _no_scores("This address redirects, so there is no page of its own to score.")
    elif status >= 400:
        scores = _no_scores("The page is broken, so there is nothing on it to score.")
    else:
        scores = _no_scores("The page's content could not be read, so it has no score.")
    changes: list[dict[str, Any]] = []
    if snap is not None and reason is None:
        crawl_types = sorted({r.schema_type for r in db.query(FactCrawlPageSchema.schema_type).filter(FactCrawlPageSchema.client_id == client.id, FactCrawlPageSchema.normalized_url == own) if r.schema_type})
        changes = _changes(snap, crawl_types, facts)

    payload = jsonable_encoder({
        "url": url, "normalized_url": own, "checked_at": now.isoformat(), "checked_by": who,
        "read": {"ok": reason is None, "reason": reason},
        "crawl": {"date": crawl_date.isoformat() if crawl_date else None, "has_page": snap is not None},
        "scores": scores, "checks": checks, "facts": facts, "schema": schema, "schema_blocks": blocks,
        "waiting": _waiting(db, client, own), "changes": changes,
        "counts": {group: sum(1 for c in checks if c["group"] == group and c["state"] == "problem") for group in ("seo", "geo")},
    })

    row = db.query(PageCheck).filter(PageCheck.client_id == client.id, PageCheck.normalized_url == own).one_or_none()
    if row is None:
        row = PageCheck(client_id=client.id, normalized_url=own)
        db.add(row)
    sitemap = read["sitemap"]
    row.raw_url, row.checked_on, row.checked_at, row.checked_by, row.was_read = url, now.date(), now, who[:320], reason is None
    row.status_code = facts.get("status_code")
    row.indexable = facts.get("indexable") if "title" in facts else None
    row.title, row.description, row.canonical_url, row.word_count = facts.get("title"), facts.get("description"), facts.get("canonical_url"), facts.get("word_count")
    row.in_sitemap = None if reason is not None or sitemap == "unread" else sitemap == "listed"
    row.payload = payload
    db.commit()
    return payload


def stored(db: Session, client: Client, raw_url: str) -> dict[str, Any] | None:
    """The latest check kept for a page, or None."""
    own = crawl_key(raw_url) or raw_url
    row = db.query(PageCheck).filter(PageCheck.client_id == client.id, PageCheck.normalized_url == own).one_or_none()
    return row.payload if row is not None else None


def recent(db: Session, client: Client) -> list[dict[str, Any]]:
    """The pages checked lately, newest first, for the list on the screen."""
    rows = db.query(PageCheck).filter(PageCheck.client_id == client.id).order_by(PageCheck.checked_at.desc()).limit(RECENT_LIMIT)
    return [{
        "url": r.raw_url, "normalized_url": r.normalized_url, "checked_at": r.checked_at.isoformat(), "checked_by": r.checked_by, "was_read": r.was_read,
        "seo_count": (r.payload.get("counts") or {}).get("seo", 0), "geo_count": (r.payload.get("counts") or {}).get("geo", 0),
        "seo_score": ((r.payload.get("scores") or {}).get("seo") or {}).get("score"), "geo_score": ((r.payload.get("scores") or {}).get("geo") or {}).get("score"),
    } for r in rows]
