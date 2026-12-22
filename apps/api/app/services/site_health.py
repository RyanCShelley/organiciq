"""Site health: two scores from the site crawl, each kept per month.

Only crawl evidence contributes to grades. LLM performance is read separately.
The weights are written down in the payload and shown on the screen.

The crawl is replaced each time it runs, so a month's scores are written when a crawl finishes and kept: the last crawl of a
month is that month's score, and it is locked once the month is over. A score on a crawl that stopped at its page limit
says so.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.urls import is_pagination
from app.ingestion.crawler.eligibility import expected_noindex, utility_page, validated_alias
from app.ingestion.crawler.identity import request_key
from app.models.client import Client
from app.models.crawl import (
    CRAWL_SOURCE_FIRST_PARTY,
    FactCrawlInternalLink,
    FactCrawlPageIssue,
    FactCrawlPageSchema,
    FactCrawlPageSnapshot,
)
from app.models.site_health import SiteHealthSnapshot
from app.services import geo_readiness as technical_geo
from app.services.site_health_context import planning_context, planning_focus

DEFAULT_PAGE_LIMIT = 500
BY_PAGE_LIMIT = 500
URLS_KEPT = 150  # per issue group, so a month's payload stays small and "new since last month" can still be told

#: SEO health: what is checked and how much each counts. Out of 100.
SEO_WEIGHTS = {
    "missing_titles": 8,
    "duplicate_titles": 7,
    "missing_descriptions": 5,
    "duplicate_descriptions": 5,
    "indexation": 15,
    "errors": 20,
    "redirects": 5,
    "links": 15,
    "schema": 10,
    "site_files": 10,
}
# Shared with Quick audits.
GEO_WEIGHTS = technical_geo.WEIGHTS
GRADES = ((97, "A+"), (93, "A"), (90, "A-"), (87, "B+"), (83, "B"), (80, "B-"), (77, "C+"), (73, "C"), (70, "C-"), (67, "D+"), (63, "D"), (60, "D-"))


def grade(score: float) -> str:
    return next((g for floor, g in GRADES if score >= floor), "F")


def _month_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _last_day(month: str) -> date:
    y, m = int(month[:4]), int(month[5:7])
    nxt = date(y + (m == 12), (m % 12) + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def _path(url: str) -> str:
    return urlsplit(url or "").path or "/"


# ── SEO health ────────────────────────────────────────────────────────────────


def _check(
    key: str,
    label: str,
    score: float,
    affected: int,
    total: int,
    urls: list[str],
    detail: str,
    duplicate_groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": key,
        "label": label,
        "weight": SEO_WEIGHTS[key],
        "measured": total > 0,
        "score": round(max(0.0, min(100.0, score))) if total else None,
        "affected": affected,
        "total": total,
        "detail": detail if total else f"No observations. {detail}",
        "urls": urls[:URLS_KEPT],
        "truncated": len(urls) > URLS_KEPT,
    }
    if duplicate_groups is not None:
        out["duplicate_groups"] = duplicate_groups
    return out


def _duplicate_groups(rows: list[Any], attr: str) -> tuple[list[dict[str, Any]], dict[str, tuple[str, int]]]:
    """Group pages flagged as duplicate by normalized shared text, keeping full counts before URLS_KEPT truncation."""
    grouped: dict[str, tuple[str, set[str]]] = {}
    for s in rows:
        raw = (getattr(s, attr) or "").strip()
        if not raw:
            continue
        norm_key = raw.lower()
        if norm_key not in grouped:
            grouped[norm_key] = (raw, set())
        grouped[norm_key][1].add(s.normalized_url)
    groups = [
        {"text": display_text, "urls": sorted(urls), "count": len(urls)}
        for display_text, urls in grouped.values()
    ]
    groups.sort(key=lambda g: (-g["count"], g["text"].lower()))
    per_url_meta = {u: (g["text"], g["count"]) for g in groups for u in g["urls"]}
    return groups, per_url_meta


def _link_outcomes(snaps, checked, edges, broken, unresolved):
    """Resolve observed hops only. A 301 with no observed destination is unknown."""
    by_url = {s.normalized_url: s for s in checked}
    exact = {request_key(s.raw_url): s.normalized_url for s in snaps}
    outcomes = {}
    redirects = {}
    dns = defaultdict(set)
    for _, target in edges:
        if target in outcomes:
            continue
        url = target
        seen = set()
        while url in by_url and url not in seen:
            seen.add(url)
            page = by_url[url]
            if not (300 <= page.status_code < 400):
                outcomes[target] = url in broken
                if outcomes[target] and target != url:
                    redirects[target] = url
                break
            url = exact.get(request_key(page.redirect_url)) if page.redirect_url else None
        else:
            outcomes[target] = None
            if url in unresolved:
                dns[target].add(url)
    return outcomes, redirects, dns


def _seo_with_findings(db: Session, client: Client, crawl_date: date) -> tuple[dict[str, Any], dict[str, Any]]:
    snaps = (
        db.query(
            FactCrawlPageSnapshot.raw_url, FactCrawlPageSnapshot.canonical_url, FactCrawlPageSnapshot.redirect_url,
            FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.status_code, FactCrawlPageSnapshot.indexable, FactCrawlPageSnapshot.title,
            FactCrawlPageSnapshot.description, FactCrawlPageSnapshot.title_duplicate, FactCrawlPageSnapshot.description_duplicate,
            FactCrawlPageSnapshot.redirect_count, FactCrawlPageSnapshot.soft_404, FactCrawlPageSnapshot.blocked_by_robots,
        )
        .filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY)
        .all()
    )
    # A skipped request or a refusal is evidence about our access, not a working or broken page.
    checked = [s for s in snaps if s.status_code is not None and s.status_code not in (401, 403, 429) and not s.blocked_by_robots]
    total = len(checked)
    # Numbered list pages (/page/2) repeat their list's template, so titles, descriptions, indexation and markup are not judged on them.
    # A broken or redirecting list page is still counted below: those are faults whatever the page is.
    # Empty metadata represents an observed absence. Two nulls mean the parser never supplied facts.
    successful = [s for s in checked if 200 <= s.status_code < 300 and not s.soft_404]
    readable = [s for s in successful if s.title is not None or s.description is not None]
    by_url = {s.normalized_url: s for s in readable}
    aliases = {u for u, s in by_url.items() if validated_alias(u, s.canonical_url, by_url)}
    candidates = [s for s in readable if s.normalized_url not in aliases
                  and not is_pagination(s.normalized_url) and not utility_page(s.normalized_url)]
    index_checks = [s for s in candidates if s.indexable or not expected_noindex(s.normalized_url)]
    ok_pages = [s for s in candidates if s.indexable]
    n_ok = len(ok_pages)
    checks: list[dict[str, Any]] = []

    def share(bad: int, whole: int) -> float:
        return bad / whole if whole else 0.0

    no_title = [s.normalized_url for s in ok_pages if not (s.title or "").strip()]
    checks.append(_check(
        "missing_titles", "Missing page titles", 100 * (1 - share(len(no_title), n_ok)), len(no_title), n_ok, no_title,
        f"{len(no_title)} of {n_ok} pages have no title",
    ))

    dup_title_rows = [s for s in ok_pages if (s.title or "").strip() and s.title_duplicate]
    title_groups, title_meta = _duplicate_groups(dup_title_rows, "title")
    dup_title = [u for g in title_groups for u in g["urls"]]
    checks.append(_check(
        "duplicate_titles", "Duplicate page titles", 100 * (1 - share(len(dup_title), n_ok)), len(dup_title), n_ok, dup_title,
        (
            f"{len(dup_title)} {'page shares' if len(dup_title) == 1 else 'pages share'} a title across "
            f"{len(title_groups)} {'group' if len(title_groups) == 1 else 'groups'}"
            if dup_title else "0 pages share a title"
        ),
        duplicate_groups=title_groups[:URLS_KEPT],
    ))

    no_desc = [s.normalized_url for s in ok_pages if not (s.description or "").strip()]
    checks.append(_check(
        "missing_descriptions", "Missing meta descriptions", 100 * (1 - share(len(no_desc), n_ok)), len(no_desc), n_ok, no_desc,
        f"{len(no_desc)} of {n_ok} pages have no meta description",
    ))

    dup_desc_rows = [s for s in ok_pages if (s.description or "").strip() and s.description_duplicate]
    desc_groups, desc_meta = _duplicate_groups(dup_desc_rows, "description")
    dup_desc = [u for g in desc_groups for u in g["urls"]]
    checks.append(_check(
        "duplicate_descriptions", "Duplicate meta descriptions", 100 * (1 - share(len(dup_desc), n_ok)), len(dup_desc), n_ok, dup_desc,
        (
            f"{len(dup_desc)} {'page shares' if len(dup_desc) == 1 else 'pages share'} a description across "
            f"{len(desc_groups)} {'group' if len(desc_groups) == 1 else 'groups'}"
            if dup_desc else "0 pages share a meta description"
        ),
        duplicate_groups=desc_groups[:URLS_KEPT],
    ))

    blocked = [s.normalized_url for s in index_checks if not s.indexable]
    checks.append(_check("indexation", "Pages open to search engines", 100 * (1 - share(len(blocked), len(index_checks))), len(blocked), len(index_checks), blocked,
                         f"{len(blocked)} pages answer normally but ask not to be indexed"))
    error_snaps = [s for s in checked if s.status_code >= 400 or s.soft_404]
    errors = [s.normalized_url for s in error_snaps]
    checks.append(_check("errors", "Broken pages (404, server errors, pages that say not found)", 100 * (1 - min(1.0, 5 * share(len(errors), total))), len(errors), total, errors,
                         f"{len(errors)} of {total} addresses are broken"))
    chain_snaps = [s for s in checked if (s.redirect_count or 0) > 1]
    chains = [s.normalized_url for s in chain_snaps]
    checks.append(_check("redirects", "Redirect chains", 100 * (1 - min(1.0, 10 * share(len(chains), total))), len(chains), total, chains,
                         f"{len(chains)} {'address passes' if len(chains) == 1 else 'addresses pass'} through more than one redirect"))

    broken = set(errors)
    edges = {(a, b) for a, b in db.query(FactCrawlInternalLink.from_url, FactCrawlInternalLink.to_url).filter(
        FactCrawlInternalLink.client_id == client.id, FactCrawlInternalLink.source == CRAWL_SOURCE_FIRST_PARTY) if a != b}
    unresolved = {u for (record,) in db.query(FactCrawlPageIssue.raw).filter(
        FactCrawlPageIssue.client_id == client.id, FactCrawlPageIssue.source == CRAWL_SOURCE_FIRST_PARTY,
        FactCrawlPageIssue.issue_code == "dns_unresolved",
    ) for u in record.get("urls", [])}
    outcomes, destinations, dns = _link_outcomes(snaps, checked, edges, broken, unresolved)
    tested = sum(outcomes[b] is not None for _, b in edges)
    unknown = len(edges) - tested
    broken_edges = [(a, b) for a, b in edges if outcomes[b]]
    dns_by_source = defaultdict(set)
    for a, b in edges:
        if b in dns:
            dns_by_source[a].update(dns[b])
    broken_targets = sorted({b for _, b in broken_edges})
    broken_by_from: dict[str, set[str]] = defaultdict(set)
    for from_u, to_u in broken_edges:
        broken_by_from[from_u].add(to_u)
    links = _check(
        "links", "Internal links to broken pages", 100 * (1 - min(1.0, 10 * share(len(broken_edges), tested))),
        len(broken_edges), tested, broken_targets,
        f"{len(broken_edges)} of {tested} checked links point to {len(broken_targets)} broken pages. {unknown} links untested.",
    )
    links.update(discovered=len(edges), unknown=unknown)
    checks.append(links)

    with_schema = {u for (u,) in db.query(FactCrawlPageSchema.normalized_url).filter(FactCrawlPageSchema.client_id == client.id, FactCrawlPageSchema.parse_error.is_(None), FactCrawlPageSchema.schema_type.isnot(None)).distinct()}
    indexable_ok = [s.normalized_url for s in ok_pages if s.indexable]
    missing = [u for u in indexable_ok if u not in with_schema]
    checks.append(_check("schema", "Pages with structured data", 100 * (1 - share(len(missing), len(indexable_ok))), len(missing), len(indexable_ok), missing,
                         f"{len(missing)} of {len(indexable_ok)} indexable pages carry no structured data"))

    site = [c for (c,) in db.query(FactCrawlPageIssue.issue_code).filter(FactCrawlPageIssue.client_id == client.id, FactCrawlPageIssue.source == CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageIssue.normalized_url.is_(None))]
    cost = {"no_robots": 40, "robots_not_accessible": 40, "robots_disallow_crawling": 100, "sitemap_missing": 30, "robots_has_errors": 30}
    lost = sum(cost.get(c, 0) for c in site)
    names = {"no_robots": "no robots.txt", "robots_not_accessible": "robots.txt could not be read", "robots_disallow_crawling": "robots.txt blocks crawling", "sitemap_missing": "no sitemap found", "robots_has_errors": "the declared sitemap does not load"}
    site_codes = [c for c in site if c in names]
    problems = [names[c] for c in site_codes]
    checks.append(_check("site_files", "robots.txt and sitemap", 100 - lost, len(problems), 2, problems, "; ".join(problems) or "robots.txt and the sitemap are in place"))

    # Site files always contribute. Other checks require a nonempty sample.
    measured = [c for c in checks if c["measured"]]
    weight = sum(c["weight"] for c in measured)
    score = round(sum(c["weight"] * c["score"] for c in measured) / weight)
    seo_payload = {
        "score": score, "grade": grade(score), "checks": checks, "pages": len(snaps),
        "checked_pages": total, "measured_weight": weight,
        "partial": total < len(snaps) or len(readable) < len(successful) or unknown > 0 or weight < sum(SEO_WEIGHTS.values()),
    }
    # Keep one record per URL for comparisons. A URL missing next month has no evidence of a fix.
    # Carry only the overflow beyond each display list. Never use a capped list as the full set.
    comparison = {
        "other_success": sorted({s.normalized_url for s in readable} - set(indexable_ok)),
        "indexable": sorted(indexable_ok),
        "overflow": {
            key: urls[URLS_KEPT:] for key, urls in (
                ("missing_titles", no_title), ("duplicate_titles", dup_title),
                ("missing_descriptions", no_desc), ("duplicate_descriptions", dup_desc),
                ("indexation", blocked), ("errors", errors), ("redirects", chains),
                ("links", broken_targets), ("schema", missing),
            ) if len(urls) > URLS_KEPT
        },
    }
    findings = {
        "comparison": comparison,
        "missing_titles": no_title,
        "duplicate_titles": title_meta,
        "missing_descriptions": no_desc,
        "duplicate_descriptions": desc_meta,
        "indexation": blocked,
        "errors": [(s.normalized_url, s.status_code, bool(s.soft_404)) for s in error_snaps],
        "redirects": [(s.normalized_url, s.redirect_count) for s in chain_snaps],
        "links": {u: sorted(targets) for u, targets in broken_by_from.items()},
        "link_destinations": destinations,
        "dns": {u: sorted(targets) for u, targets in dns_by_source.items()},
        "schema": missing,
        "site_files": site_codes,
    }
    return seo_payload, findings


def seo_health(db: Session, client: Client, crawl_date: date) -> dict[str, Any]:
    return _seo_with_findings(db, client, crawl_date)[0]


def _geo_with_items(db: Session, client: Client) -> tuple[dict[str, Any], dict[str, list[dict[str, str | None]]]]:
    signals, items = technical_geo.evaluate(db, client)
    measured = [s for s in signals if s["measured"] and s["score"] is not None]
    weight = sum(s["weight"] for s in measured)
    score = round(sum(s["weight"] * s["score"] for s in measured) / weight) if weight else None
    unknown_access = any(s["key"] == "crawler" and s["detail"].get("unknown") for s in signals)
    return {
        "version": 2, "score": score, "grade": grade(score) if score is not None else None,
        "measured_weight": weight, "partial": weight < 100 or unknown_access,
        "signals": [{**s, "items": items[s["key"]][:URLS_KEPT], "affected": len(items[s["key"]])} for s in signals],
    }, items


def geo_readiness(db: Session, client: Client) -> dict[str, Any]:
    return _geo_with_items(db, client)[0]


# ── By-page & site-wide merging with deterministic prescribed fixes ───────────

SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}

_SEO_LABELS = {
    "missing_titles": "Missing page titles",
    "duplicate_titles": "Duplicate page titles",
    "missing_descriptions": "Missing meta descriptions",
    "duplicate_descriptions": "Duplicate meta descriptions",
    "indexation": "Pages open to search engines",
    "errors": "Broken pages (404, server errors, pages that say not found)",
    "redirects": "Redirect chains",
    "links": "Internal links to broken pages",
    "schema": "Pages with structured data",
    "site_files": "robots.txt and sitemap",
    "titles": "Page titles",
    "descriptions": "Meta descriptions",
}

_SITE_FILE_FIXES: dict[str, tuple[str, str, str, str]] = {
    "no_robots": (
        "high",
        "/robots.txt",
        "No robots.txt file was found at the root domain.",
        "Publish /robots.txt allowing search and AI crawlers and declaring your XML sitemap URL.",
    ),
    "no robots.txt": (
        "high",
        "/robots.txt",
        "No robots.txt file was found at the root domain.",
        "Publish /robots.txt allowing search and AI crawlers and declaring your XML sitemap URL.",
    ),
    "robots_not_accessible": (
        "high",
        "/robots.txt",
        "robots.txt could not be read due to an HTTP or network error.",
        "Ensure /robots.txt returns HTTP 200 OK (text/plain) and is not blocked by a firewall or WAF.",
    ),
    "robots.txt could not be read": (
        "high",
        "/robots.txt",
        "robots.txt could not be read due to an HTTP or network error.",
        "Ensure /robots.txt returns HTTP 200 OK (text/plain) and is not blocked by a firewall or WAF.",
    ),
    "robots_disallow_crawling": (
        "high",
        "/robots.txt",
        "robots.txt disallows crawling across the site.",
        "Remove the broad Disallow: / rule from /robots.txt so search engines can crawl public pages.",
    ),
    "robots.txt blocks crawling": (
        "high",
        "/robots.txt",
        "robots.txt disallows crawling across the site.",
        "Remove the broad Disallow: / rule from /robots.txt so search engines can crawl public pages.",
    ),
    "sitemap_missing": (
        "medium",
        "XML Sitemap",
        "No XML sitemap was found in robots.txt or standard locations.",
        "Generate an XML sitemap of canonical indexable URLs and add a Sitemap: line to /robots.txt.",
    ),
    "no sitemap found": (
        "medium",
        "XML Sitemap",
        "No XML sitemap was found in robots.txt or standard locations.",
        "Generate an XML sitemap of canonical indexable URLs and add a Sitemap: line to /robots.txt.",
    ),
    "robots_has_errors": (
        "medium",
        "XML Sitemap",
        "The sitemap URL declared in robots.txt does not load.",
        "Repair the sitemap endpoint or update the Sitemap: URL in /robots.txt so it returns valid XML with HTTP 200.",
    ),
    "the declared sitemap does not load": (
        "medium",
        "XML Sitemap",
        "The sitemap URL declared in robots.txt does not load.",
        "Repair the sitemap endpoint or update the Sitemap: URL in /robots.txt so it returns valid XML with HTTP 200.",
    ),
    "ai_crawlers_blocked": (
        "medium",
        "/robots.txt",
        "robots.txt blocks one or more AI crawlers.",
        "Review Disallow rules in /robots.txt for AI user-agents and allow access where desired.",
    ),
}


def _site_file_issue(code_or_text: str, *, label: str | None = None) -> dict[str, Any]:
    resolved_label = label or _SEO_LABELS["site_files"]
    spec = _SITE_FILE_FIXES.get(code_or_text)
    if spec:
        severity, subject, problem, fix = spec
    else:
        severity = "medium"
        subject = "Site files"
        problem = f"Site-level crawl issue: {code_or_text}."
        fix = "Inspect /robots.txt and XML sitemap configuration at the root domain and resolve the reported issue."
    return {
        "source": "seo",
        "key": "site_files",
        "label": resolved_label,
        "severity": severity,
        "subject": subject,
        "problem": problem,
        "fix": fix,
    }


def _seo_issue(
    key: str,
    *,
    label: str | None = None,
    shared_text: str | None = None,
    shared_count: int | None = None,
    status_code: int | None = None,
    soft_404: bool = False,
    redirect_count: int | None = None,
    broken_targets: list[str] | None = None,
    destinations: dict[str, str] | None = None,
    legacy_links: bool = False,
) -> dict[str, Any]:
    resolved_label = label or _SEO_LABELS.get(key, key)
    subject: str | None = None

    if key == "missing_titles":
        severity = "high"
        problem = "This indexable page has no <title> tag."
        fix = "Write a unique, descriptive <title> tag (50–60 characters) summarizing the page's topic and primary keyword."
    elif key == "duplicate_titles":
        severity = "medium"
        if shared_text:
            subject = shared_text
            if (shared_count or 0) > 1:
                others = shared_count - 1  # type: ignore[operator]
                problem = f"Shares the title “{shared_text}” with {others} other {'page' if others == 1 else 'pages'}."
            else:
                problem = f"Flagged with duplicate title “{shared_text}”."
        else:
            problem = "This page shares its <title> tag with other pages."
        fix = "Rewrite the <title> tag so it is unique to this URL and clearly differentiates its content."
    elif key == "missing_descriptions":
        severity = "medium"
        problem = "This indexable page has no meta description."
        fix = "Add a unique meta description (140–155 characters) summarizing the page to improve search click-through rate."
    elif key == "duplicate_descriptions":
        severity = "medium"
        if shared_text:
            snippet = shared_text if len(shared_text) <= 120 else shared_text[:117] + "..."
            subject = snippet
            if (shared_count or 0) > 1:
                others = shared_count - 1  # type: ignore[operator]
                problem = f"Shares the meta description “{snippet}” with {others} other {'page' if others == 1 else 'pages'}."
            else:
                problem = f"Flagged with duplicate meta description “{snippet}”."
        else:
            problem = "This page shares its meta description with other pages."
        fix = "Write a unique meta description (140–155 characters) tailored specifically to this page's content."
    elif key == "indexation":
        severity = "high"
        problem = "This page responds but is excluded from indexing. Confirm whether it should appear in search."
        fix = "Check the robots directives. Change them only if the page is intended for search. Leave intentional exclusions in place."
    elif key == "errors":
        severity = "high"
        code = status_code or 0
        if soft_404 and code < 400:
            subject = "Soft 404"
            problem = "Returns HTTP 200 OK, but page content says not found (soft 404)."
            fix = "Return HTTP 404/410 if removed, or restore valid content."
        elif code >= 500:
            subject = f"HTTP {code}"
            problem = f"Returned server error HTTP {code}."
            fix = "Check server logs and fix the 5xx error so the URL returns HTTP 200."
        elif code >= 400:
            subject = f"HTTP {code}"
            problem = f"Returned HTTP {code}."
            fix = "Restore the page, 301-redirect it to the closest live page, or remove internal links to it."
        else:
            problem = "Returned a broken status (4xx/5xx) or soft-404 response."
            fix = "Restore the page, 301-redirect it to the closest live page, or remove internal links to it."
    elif key == "redirects":
        severity = "medium"
        if redirect_count:
            subject = f"{redirect_count} redirects"
            problem = f"Passes through {redirect_count} redirects before reaching the destination."
        else:
            problem = "Passes through a multi-hop redirect chain."
        fix = "Collapse the chain to a single 301 redirect and update internal links to point directly to the final canonical URL."
    elif key == "links":
        severity = "medium"
        if broken_targets and not legacy_links:
            n = len(broken_targets)
            preview = ", ".join(
                f"{u} → {destinations[u]}" if destinations and u in destinations else u
                for u in broken_targets[:3]
            )
            if n > 3:
                preview += f" (+{n - 3} more)"
            problem = f"Links internally to {n} broken {'page' if n == 1 else 'pages'}: {preview}."
            fix = "Edit links on this page to point to live 200 URLs or remove dead links."
        else:
            problem = "Internal links elsewhere on the site point to this broken URL."
            fix = "Update internal links pointing here to a live URL, or restore/301-redirect this URL."
    elif key == "schema":
        severity = "medium"
        problem = "This indexable page has no valid structured data markup."
        fix = "Use the Machine Readability (Schema) tool to generate and add valid JSON-LD structured data matching the page type (Product, Service, Article, or LocalBusiness)."
    elif key == "titles":
        severity = "medium"
        problem = "Missing or duplicate <title> tag reported in this snapshot."
        fix = "Ensure the page has a unique, descriptive <title> tag (50–60 characters)."
    elif key == "descriptions":
        severity = "medium"
        problem = "Missing or duplicate meta description reported in this snapshot."
        fix = "Ensure the page has a unique meta description (140–155 characters)."
    else:
        severity = "medium"
        problem = f"SEO check “{resolved_label}” flagged this page."
        fix = "Inspect this URL for the flagged SEO issue and update the page accordingly."

    return {
        "source": "seo",
        "key": key,
        "label": resolved_label,
        "severity": severity,
        "subject": subject,
        "problem": problem,
        "fix": fix,
    }


def _geo_severity(key: str, item: dict[str, Any]) -> str:
    text = f"{item.get('problem') or ''} {item.get('text') or ''}".lower()
    if key == "schema":
        return "high" if "organization" in text else "medium"
    if key == "entity":
        return "high" if "no title" in text else "medium"
    if key in ("crawler", "citation"):
        return "high"
    if key in ("faq", "depth", "attribution"):
        return "medium"
    if key == "graph":
        return "medium" if "never named the brand" in text else "low"
    return "medium"


def _geo_issue(sig_key: str, sig_label: str, item: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "geo",
        "key": sig_key,
        "label": sig_label,
        "severity": _geo_severity(sig_key, item),
        "subject": item.get("subject"),
        "problem": item.get("problem") or item.get("text") or f"GEO signal “{sig_label}” flagged an issue.",
        "fix": item.get("fix") or "Improve structured data, entity clarity, and citable content for this GEO signal.",
    }


def _assemble_page_views(
    pages_issues: dict[str, list[dict[str, Any]]],
    site_wide: list[dict[str, Any]],
    contexts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    contexts = contexts or {}
    by_page: list[dict[str, Any]] = []
    for url, issues in pages_issues.items():
        if not issues:
            continue
        sorted_issues = sorted(
            issues,
            key=lambda i: (-SEVERITY_RANK[i["severity"]], 0 if i["source"] == "seo" else 1, i["key"], i.get("subject") or ""),
        )
        seo_count = sum(1 for i in sorted_issues if i["source"] == "seo")
        geo_count = sum(1 for i in sorted_issues if i["source"] == "geo")
        highest = max(sorted_issues, key=lambda i: SEVERITY_RANK[i["severity"]])["severity"]
        by_page.append({
            "url": url,
            "issue_count": len(sorted_issues),
            "seo_count": seo_count,
            "geo_count": geo_count,
            "highest_severity": highest,
            "issues": sorted_issues,
            **({"planning_context": contexts[url]} if url in contexts else {}),
        })
    # Rank before the page cap so a critical client page cannot be crowded out.
    by_page.sort(key=lambda p: (
        not p.get("planning_context", {}).get("priority_page"),
        -p["issue_count"], -SEVERITY_RANK[p["highest_severity"]], p["url"],
    ))
    sorted_site_wide = sorted(
        site_wide,
        key=lambda i: (-SEVERITY_RANK[i["severity"]], 0 if i["source"] == "seo" else 1, i["key"], i.get("subject") or "", i["problem"]),
    )
    return {"by_page": by_page[:BY_PAGE_LIMIT], "site_wide": sorted_site_wide}


def _build_page_views(
    seo_payload: dict[str, Any],
    seo_findings: dict[str, Any],
    geo_payload: dict[str, Any],
    geo_items: dict[str, list[dict[str, str | None]]],
    contexts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pages_issues: dict[str, list[dict[str, Any]]] = defaultdict(list)
    site_wide: list[dict[str, Any]] = []
    seo_labels = {c["key"]: c["label"] for c in seo_payload.get("checks", [])}

    for url in seo_findings.get("missing_titles", []):
        pages_issues[url].append(_seo_issue("missing_titles", label=seo_labels.get("missing_titles")))
    for url, (shared_text, shared_count) in seo_findings.get("duplicate_titles", {}).items():
        pages_issues[url].append(
            _seo_issue("duplicate_titles", label=seo_labels.get("duplicate_titles"), shared_text=shared_text, shared_count=shared_count)
        )
    for url in seo_findings.get("missing_descriptions", []):
        pages_issues[url].append(_seo_issue("missing_descriptions", label=seo_labels.get("missing_descriptions")))
    for url, (shared_text, shared_count) in seo_findings.get("duplicate_descriptions", {}).items():
        pages_issues[url].append(
            _seo_issue("duplicate_descriptions", label=seo_labels.get("duplicate_descriptions"), shared_text=shared_text, shared_count=shared_count)
        )
    for url in seo_findings.get("indexation", []):
        pages_issues[url].append(_seo_issue("indexation", label=seo_labels.get("indexation")))
    for url, status_code, is_soft in seo_findings.get("errors", []):
        pages_issues[url].append(_seo_issue("errors", label=seo_labels.get("errors"), status_code=status_code, soft_404=is_soft))
    for url, redir_count in seo_findings.get("redirects", []):
        pages_issues[url].append(_seo_issue("redirects", label=seo_labels.get("redirects"), redirect_count=redir_count))
    for from_url, broken_targets in seo_findings.get("links", {}).items():
        pages_issues[from_url].append(_seo_issue("links", label=seo_labels.get("links"), broken_targets=broken_targets,
                       destinations=seo_findings.get("link_destinations")))
    for url, targets in seo_findings.get("dns", {}).items():
        pages_issues[url].append({
            "source": "seo", "key": "dns", "label": "Verify unresolved links", "severity": "medium",
            "subject": None, "problem": "The crawler could not resolve the hostname for " + ", ".join(targets),
            "fix": "Retry from another network. If the hostname is retired, replace the link with the verified live URL.",
        })
    for url in seo_findings.get("schema", []):
        pages_issues[url].append(_seo_issue("schema", label=seo_labels.get("schema")))
    for code in seo_findings.get("site_files", []):
        site_wide.append(_site_file_issue(code, label=seo_labels.get("site_files")))

    geo_labels = {s["key"]: s["label"] for s in geo_payload.get("signals", [])}
    for sig_key, items in geo_items.items():
        sig_label = geo_labels.get(sig_key, sig_key)
        for item in items:
            issue = _geo_issue(sig_key, sig_label, item)
            url = item.get("url")
            if url:
                pages_issues[url].append(issue)
            else:
                site_wide.append(issue)

    return _assemble_page_views(pages_issues, site_wide, contexts)


def _synthesize_by_page_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Deterministically build by_page and site_wide on read for legacy locked snapshots lacking them."""
    pages_issues: dict[str, list[dict[str, Any]]] = defaultdict(list)
    site_wide: list[dict[str, Any]] = []

    for c in payload.get("seo", {}).get("checks", []):
        key = c.get("key") or ""
        label = c.get("label") or _SEO_LABELS.get(key, key)
        urls = c.get("urls") or []
        if key == "site_files":
            for code_or_text in urls:
                site_wide.append(_site_file_issue(code_or_text, label=label))
            continue
        if key in ("duplicate_titles", "duplicate_descriptions") and c.get("duplicate_groups"):
            dup_meta: dict[str, tuple[str, int]] = {}
            for g in c["duplicate_groups"]:
                g_text = g.get("text") or ""
                g_count = int(g.get("count") or len(g.get("urls") or []))
                for u in g.get("urls") or []:
                    dup_meta[u] = (g_text, g_count)
            seen: set[str] = set()
            for u in list(dup_meta.keys()) + list(urls):
                if u in seen:
                    continue
                seen.add(u)
                meta = dup_meta.get(u)
                if meta:
                    pages_issues[u].append(_seo_issue(key, label=label, shared_text=meta[0], shared_count=meta[1]))
                else:
                    pages_issues[u].append(_seo_issue(key, label=label))
            continue
        for u in urls:
            pages_issues[u].append(_seo_issue(key, label=label, legacy_links=(key == "links")))

    for sig in payload.get("geo", {}).get("signals", []):
        if not sig.get("measured"):
            continue
        sig_key = sig.get("key") or ""
        sig_label = sig.get("label") or sig_key
        for item in sig.get("items") or []:
            issue = _geo_issue(sig_key, sig_label, item)
            url = item.get("url")
            if url:
                pages_issues[url].append(issue)
            else:
                site_wide.append(issue)

    return _assemble_page_views(pages_issues, site_wide)


# ── The month ─────────────────────────────────────────────────────────────────


def _crawl_info(db: Session, client: Client) -> dict[str, Any] | None:
    row = db.query(func.max(FactCrawlPageSnapshot.snapshot_date), func.count()).filter(
        FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY).one()
    if not row[0]:
        return None
    limit = client.crawl_page_limit or DEFAULT_PAGE_LIMIT
    access = db.query(FactCrawlPageIssue.raw).filter_by(
        client_id=client.id, source=CRAWL_SOURCE_FIRST_PARTY, issue_code="ai_search_access", snapshot_date=row[0],
    ).scalar()
    hit_limit = (access or {}).get("hit_page_limit", row[1] >= limit)
    return {"date": row[0], "pages": row[1], "limit": limit, "hit_limit": hit_limit}


def build(db: Session, client: Client) -> dict[str, Any] | None:
    """Both scores from the crawl held now, or None if the site has not been crawled."""
    info = _crawl_info(db, client)
    if info is None:
        return None
    seo_payload, seo_findings = _seo_with_findings(db, client, info["date"])
    geo_payload, geo_items = _geo_with_items(db, client)
    page_views = _build_page_views(seo_payload, seo_findings, geo_payload, geo_items,
                                   planning_context(db, client.id, info["date"]))
    return {
        "crawl": {"date": info["date"].isoformat(), "pages": info["pages"], "limit": info["limit"], "hit_limit": info["hit_limit"]},
        "seo": seo_payload,
        "_comparison": seo_findings["comparison"],
        "geo": geo_payload,
        "weights": {"seo": SEO_WEIGHTS, "geo": GEO_WEIGHTS},
        **page_views,
    }


def record(db: Session, client: Client, today: date | None = None) -> SiteHealthSnapshot | None:
    """Write the scores for the month of the crawl just held. Each crawl in a month overwrites that month's row, so the last
    crawl of the month is its score; a month that is over is no longer written."""
    payload = build(db, client)
    if payload is None:
        return None
    crawl_date = date.fromisoformat(payload["crawl"]["date"])
    month = _month_of(crawl_date)
    row = db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month == month).one_or_none()
    if row is None:
        row = SiteHealthSnapshot(client_id=client.id, month=month)
        db.add(row)
    from fastapi.encoders import jsonable_encoder

    row.crawl_date, row.payload = crawl_date, jsonable_encoder(payload)
    try:
        db.commit()
    except IntegrityError:
        # Another request wrote this month's row first: take theirs and write over it.
        db.rollback()
        row = db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month == month).one()
        row.crawl_date, row.payload = crawl_date, jsonable_encoder(payload)
        db.commit()
    return row


def _items_lack_advice(payload: dict[str, Any] | None) -> bool:
    return any("problem" not in i for sig in (payload or {}).get("geo", {}).get("signals", []) for i in sig.get("items") or [])


def _payload_needs_upgrade(payload: dict[str, Any] | None) -> bool:
    if not payload:
        return True
    if _items_lack_advice(payload):
        return True
    keys = {c.get("key") for c in payload.get("seo", {}).get("checks", [])}
    if "titles" in keys or "descriptions" in keys:
        return True
    if "by_page" not in payload or "site_wide" not in payload:
        return True
    return False


def _issue_sets(payload: dict[str, Any] | None) -> dict[str, set[str]]:
    data = payload or {}
    overflow = data.get("_comparison", {}).get("overflow", {})
    sets = {}
    for check in data.get("seo", {}).get("checks", []):
        key = check["key"]
        if check.get("truncated", len(check["urls"]) >= URLS_KEPT) and key not in overflow:
            continue  # Legacy or incomplete snapshot.
        sets[key] = set(check["urls"]) | set(overflow.get(key, []))
    for sig in data.get("geo", {}).get("signals", []):
        items = sig.get("items") or []
        if not sig.get("measured") or sig.get("affected", len(items)) > len(items):
            continue
        sets[f"geo:{sig['key']}"] = {f"{i.get('url') or ''}|{i['text']}" for i in items}
    return sets


def months(db: Session, client: Client) -> list[str]:
    """Months that have scores, newest first."""
    return [m for (m,) in db.query(SiteHealthSnapshot.month).filter(SiteHealthSnapshot.client_id == client.id).order_by(SiteHealthSnapshot.month.desc())]


def crawls(db: Session, client: Client) -> list[dict[str, Any]]:
    """Stored crawl snapshots for this client, newest first."""
    rows = (
        db.query(SiteHealthSnapshot)
        .filter(SiteHealthSnapshot.client_id == client.id)
        .order_by(SiteHealthSnapshot.crawl_date.desc(), SiteHealthSnapshot.month.desc())
        .all()
    )
    return [
        {
            "month": r.month,
            "crawl_date": r.crawl_date.isoformat(),
            "seo": (r.payload or {}).get("seo", {}).get("score"),
            "geo": (r.payload or {}).get("geo", {}).get("score"),
        }
        for r in rows
    ]


def default_month(db: Session, client: Client) -> str | None:
    """The month of the crawl held now (or the newest scored month if the site has no crawl)."""
    info = _crawl_info(db, client)
    return _month_of(info["date"]) if info else next(iter(months(db, client)), None)


def for_month(
    db: Session,
    client: Client,
    month: str,
    today: date | None = None,
    compare_to: str | None = None,
) -> dict[str, Any] | None:
    """The month's scores with an earlier crawl/month beside them, and what is new or fixed since."""
    today = today or date.today()
    over = _last_day(month) < today
    row = db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month == month).one_or_none()
    info = _crawl_info(db, client)
    # The crawl held now belongs to one month. While that month is running its row follows each look; once it is over the row is kept as it was.
    # Never upgrade an archived blended score to a different scoring formula.
    if info is not None and _month_of(info["date"]) == month and (
        row is None or not over or (row.payload.get("geo", {}).get("version") == 2 and _payload_needs_upgrade(row.payload))
    ):
        record(db, client)
    row = db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month == month).one_or_none()
    if row is None:
        return None
    y, m = int(month[:4]), int(month[5:7])
    default_prev = f"{y - (m == 1):04d}-{(m - 2) % 12 + 1:02d}"
    target_prev = compare_to if compare_to and compare_to != month else default_prev
    prev = db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month == target_prev).one_or_none()
    if prev is None and compare_to is None:
        prev = (
            db.query(SiteHealthSnapshot)
            .filter(SiteHealthSnapshot.client_id == client.id, SiteHealthSnapshot.month < month)
            .order_by(SiteHealthSnapshot.month.desc())
            .first()
        )
    payload = row.payload
    if "by_page" not in payload or "site_wide" not in payload:
        payload = {**payload, **_synthesize_by_page_from_payload(payload)}
    changes = []
    previous = None
    if prev is not None:
        # Keep SEO history when the previous GEO score included AI responses.
        same_geo = prev.payload["geo"].get("version") == payload["geo"].get("version")
        previous = {
            "month": prev.month, "crawl_date": prev.crawl_date.isoformat(),
            "seo": prev.payload["seo"]["score"],
            "geo": prev.payload["geo"]["score"] if same_geo else None,
        }
        now_sets, was_sets = _issue_sets(payload), _issue_sets(prev.payload)
        labels = {c["key"]: c["label"] for c in payload["seo"]["checks"]}
        labels.update({f"geo:{x['key']}": f"GEO: {x['label']}" for x in payload["geo"]["signals"]})
        evidence = payload.get("_comparison", {})
        indexable = set(evidence.get("indexable", []))
        success = indexable | set(evidence.get("other_success", []))
        for key, urls in now_sets.items():
            if key.startswith("geo:") and not same_geo:
                continue
            if key not in was_sets:
                continue  # a check that did not exist last month has nothing to compare with: every URL would read as new
            new = sorted(urls - was_sets[key])
            gone = was_sets[key] - urls
            if key.startswith("geo:"):
                # A different finding on the same URL may simply be new wording.
                if key == "geo:crawler" and any(s["detail"].get("unknown") for s in payload["geo"]["signals"] if s["key"] == "crawler"):
                    # Some paths could not be checked this time.
                    gone = set()
                still_flagged = {item.partition("|")[0] for item in urls}
                rechecked = indexable - still_flagged
                fixed = sorted(item for item in gone if item.partition("|")[0] in rechecked)
            elif key == "site_files":
                fixed = sorted(gone) if evidence and "robots.txt could not be read" not in urls else []
            else:
                eligible = success if key in {"links", "errors", "redirects"} else indexable
                fixed = sorted(gone & eligible)
            if new or fixed:
                changes.append({"key": key, "label": labels[key], "new": new[:50], "fixed": fixed[:50], "new_count": len(new), "fixed_count": len(fixed)})
    locked = over
    return {
        **{k: v for k, v in payload.items() if k != "_comparison"}, "month": month, "locked": locked, "crawl_date": row.crawl_date.isoformat(),
        "planning_month": _month_of(today), "planning_focus": planning_focus(db, client.id, today),
        "previous": previous,
        "changes": changes,
    }
