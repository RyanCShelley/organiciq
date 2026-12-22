"""Site health: two scores from the site crawl, each kept per month.

SEO health says whether the site is technically sound for search. GEO readiness says whether it is ready to be read and
cited by AI answers, and is ported from the GEO Grader's retrievability score (same signals, same weights, same grades).
The weights are written down in the payload and shown on the screen.

The crawl is replaced each time it runs, so a month's scores are written when a crawl finishes and kept: the last crawl of a
month is that month's score, and it is locked once the month is over. A score on a crawl that stopped at its page limit
says so.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.client import Client
from app.models.crawl import (
    CRAWL_SOURCE_FIRST_PARTY,
    FactCrawlInternalLink,
    FactCrawlPageIssue,
    FactCrawlPageSchema,
    FactCrawlPageSnapshot,
)
from app.models.site_health import SiteHealthSnapshot
from app.services.competitors import bare_domain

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
#: GEO readiness: the GEO Grader's weights.
GEO_WEIGHTS = {"schema": 15, "faq": 10, "entity": 10, "crawler": 10, "citation": 20, "depth": 15, "graph": 10, "attribution": 10}

GRADES = ((97, "A+"), (93, "A"), (90, "A-"), (87, "B+"), (83, "B"), (80, "B-"), (77, "C+"), (73, "C"), (70, "C-"), (67, "D+"), (63, "D"), (60, "D-"))


def grade(score: float) -> str:
    return next((g for floor, g in GRADES if score >= floor), "F")


def _month_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _last_day(month: str) -> date:
    y, m = int(month[:4]), int(month[5:7])
    nxt = date(y + (m == 12), (m % 12) + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


_PAGINATION = re.compile(r"(^|/)(page/\d+|page-\d+|p/\d+)/?$", re.I)
_PAGINATION_QUERY = re.compile(r"(^|&)(page|paged|pg|p)=\d+(&|$)", re.I)


def is_pagination(url: str) -> bool:
    """A numbered page of a list (/author/x/page/2, ?page=3): it repeats its list's template, so it is not judged on its own."""
    parts = urlsplit(url or "")
    return bool(_PAGINATION.search(parts.path) or _PAGINATION_QUERY.search(parts.query))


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
        "score": round(max(0.0, min(100.0, score))),
        "affected": affected,
        "total": total,
        "detail": detail,
        "urls": urls[:URLS_KEPT],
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


def _seo_with_findings(db: Session, client: Client, crawl_date: date) -> tuple[dict[str, Any], dict[str, Any]]:
    snaps = (
        db.query(
            FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.status_code, FactCrawlPageSnapshot.indexable, FactCrawlPageSnapshot.title,
            FactCrawlPageSnapshot.description, FactCrawlPageSnapshot.title_duplicate, FactCrawlPageSnapshot.description_duplicate,
            FactCrawlPageSnapshot.redirect_count, FactCrawlPageSnapshot.soft_404, FactCrawlPageSnapshot.blocked_by_robots,
        )
        .filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY)
        .all()
    )
    total = len(snaps)
    # Numbered list pages (/page/2) repeat their list's template, so titles, descriptions, indexation and markup are not judged on them.
    # A broken or redirecting list page is still counted below: those are faults whatever the page is.
    ok_pages = [s for s in snaps if s.status_code is not None and 200 <= s.status_code < 300 and not s.blocked_by_robots and not is_pagination(s.normalized_url)]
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

    blocked = [s.normalized_url for s in ok_pages if not s.indexable]
    checks.append(_check("indexation", "Pages open to search engines", 100 * (1 - share(len(blocked), n_ok)), len(blocked), n_ok, blocked,
                         f"{len(blocked)} pages answer normally but ask not to be indexed"))
    error_snaps = [s for s in snaps if (s.status_code or 0) >= 400 or s.soft_404]
    errors = [s.normalized_url for s in error_snaps]
    checks.append(_check("errors", "Broken pages (404, server errors, pages that say not found)", 100 * (1 - min(1.0, 5 * share(len(errors), total))), len(errors), total, errors,
                         f"{len(errors)} of {total} addresses are broken"))
    chain_snaps = [s for s in snaps if (s.redirect_count or 0) > 1]
    chains = [s.normalized_url for s in chain_snaps]
    checks.append(_check("redirects", "Redirect chains", 100 * (1 - min(1.0, 10 * share(len(chains), total))), len(chains), total, chains,
                         f"{len(chains)} {'address passes' if len(chains) == 1 else 'addresses pass'} through more than one redirect"))

    status = {s.normalized_url: (s.status_code or 0) for s in snaps}
    edges = {(a, b) for a, b in db.query(FactCrawlInternalLink.from_url, FactCrawlInternalLink.to_url).filter(
        FactCrawlInternalLink.client_id == client.id, FactCrawlInternalLink.source == CRAWL_SOURCE_FIRST_PARTY)}
    broken_edges = [(a, b) for a, b in edges if status.get(b, 0) >= 400]
    broken_targets = sorted({b for _, b in broken_edges})
    broken_by_from: dict[str, set[str]] = defaultdict(set)
    for from_u, to_u in broken_edges:
        broken_by_from[from_u].add(to_u)
    checks.append(_check("links", "Internal links to broken pages", 100 * (1 - min(1.0, 10 * share(len(broken_edges), len(edges)))), len(broken_edges), len(edges), broken_targets,
                         f"{len(broken_edges)} of {len(edges)} internal links point at a broken page ({len(broken_targets)} different pages)"))

    with_schema = {u for (u,) in db.query(FactCrawlPageSchema.normalized_url).filter(FactCrawlPageSchema.client_id == client.id, FactCrawlPageSchema.parse_error.is_(None)).distinct()}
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

    score = round(sum(c["weight"] * c["score"] for c in checks) / sum(SEO_WEIGHTS.values()))
    seo_payload = {"score": score, "grade": grade(score), "checks": checks, "pages": total}
    findings = {
        "missing_titles": no_title,
        "duplicate_titles": title_meta,
        "missing_descriptions": no_desc,
        "duplicate_descriptions": desc_meta,
        "indexation": blocked,
        "errors": [(s.normalized_url, s.status_code, bool(s.soft_404)) for s in error_snaps],
        "redirects": [(s.normalized_url, s.redirect_count) for s in chain_snaps],
        "links": {u: sorted(targets) for u, targets in broken_by_from.items()},
        "schema": missing,
        "site_files": site_codes,
    }
    return seo_payload, findings


def seo_health(db: Session, client: Client, crawl_date: date) -> dict[str, Any]:
    return _seo_with_findings(db, client, crawl_date)[0]


# ── GEO readiness (ported from the GEO Grader) ───────────────────────────────

_LD_TYPES = ("localbusiness", "organization", "service", "faqpage", "product", "professionalservice")
_ATTRIBUTION = ("source:", "according to", "based on", "references:", "[", "cited")
_MONTHS = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\b", re.I)


def _schema_signal(rows: list[Any]) -> tuple[int, dict[str, Any]]:
    """JSON-LD anywhere 40, +10 for each business-relevant type in it (to 80), microdata +20."""
    ld = [r for r in rows if r.syntax == "json_ld"]
    score = 0
    found: list[str] = []
    if ld:
        score += 40
        text = " ".join(((r.schema_type or "") + " " + (r.raw_text or "")).lower() for r in ld)
        for t in _LD_TYPES:
            if t in text:
                score += 10
                found.append(t)
        score = min(score, 80)
    if any(r.syntax == "microdata" for r in rows):
        score += 20
    return min(score, 100), {"json_ld_blocks": len(ld), "types": found, "microdata": any(r.syntax == "microdata" for r in rows)}


FAQ_PAGES = 25


def _faq_pages(db: Session, client: Client, rows: list[Any], snaps: list[Any]) -> tuple[list[tuple[str, float | None]], set[str]]:
    """The pages FAQ markup is judged on, and which of them carry it.

    A page-by-page measure: the 25 pages Search Console shows most in the last 90 days (the ones that matter), or, with no Search
    Console data, the first 25 indexable pages crawled. Each either has FAQPage markup or does not.
    """
    from app.models.gsc import FactGscQueryPage

    ok = {s.normalized_url for s in snaps if s.status_code and 200 <= s.status_code < 300 and s.indexable and not is_pagination(s.normalized_url)}
    newest = db.query(func.max(FactGscQueryPage.date)).filter(FactGscQueryPage.client_id == client.id).scalar()
    pages: list[tuple[str, float | None]] = []
    if newest:
        top = db.query(FactGscQueryPage.normalized_url, func.sum(FactGscQueryPage.impressions)).filter(
            FactGscQueryPage.client_id == client.id, FactGscQueryPage.date > date.fromordinal(newest.toordinal() - 90)).group_by(FactGscQueryPage.normalized_url).order_by(func.sum(FactGscQueryPage.impressions).desc()).limit(FAQ_PAGES * 3).all()
        pages = [(u, float(i)) for u, i in top if u in ok][:FAQ_PAGES]
    if not pages:
        pages = [(u, None) for u in sorted(ok)[:FAQ_PAGES]]
    faq = {r.normalized_url for r in rows if r.syntax == "json_ld" and "faqpage" in ((r.schema_type or "") + (r.raw_text or "")).lower()}
    return pages, faq


def _faq_signal(pages: list[tuple[str, float | None]], faq: set[str]) -> int:
    """The share of those pages that carry FAQPage markup. (The GEO Grader scores one page, and gives 50 for the markup and 50 for
    headings and accordions, which the crawl does not store; here each page either has the markup or does not.)"""
    return round(100 * sum(1 for u, _ in pages if u in faq) / len(pages)) if pages else 0


def _entity_signal(db: Session, client: Client, rows: list[Any], snaps: list[Any]) -> tuple[int, dict[str, Any]]:
    """Title and description on the indexable pages (25 each, by share), an about page 15, a contact page 10, a phone 15 and an
    address 10 (both read from the structured data)."""
    ok = [s for s in snaps if s.status_code and 200 <= s.status_code < 300 and s.indexable and not is_pagination(s.normalized_url)]
    t = (sum(1 for s in ok if (s.title or "").strip()) / len(ok)) if ok else 0
    d = (sum(1 for s in ok if (s.description or "").strip()) / len(ok)) if ok else 0
    paths = [_path(s.normalized_url).lower() for s in snaps if s.status_code and 200 <= s.status_code < 300]
    about = any("/about" in p for p in paths)
    contact = any("/contact" in p for p in paths)
    blob = " ".join((r.raw_text or "").lower() for r in rows)
    phone = "telephone" in blob
    address = "streetaddress" in blob or "postaladdress" in blob or '"address"' in blob
    score = round(25 * t + 25 * d + 15 * about + 10 * contact + 15 * phone + 10 * address)
    return min(score, 100), {"title_share": round(t, 2), "description_share": round(d, 2), "about_page": about, "contact_page": contact, "phone_in_markup": phone, "address_in_markup": address}


def _crawler_signal(db: Session, client: Client) -> tuple[int, list[str]]:
    row = db.query(FactCrawlPageIssue.raw).filter(FactCrawlPageIssue.client_id == client.id, FactCrawlPageIssue.issue_code == "ai_crawlers_blocked").first()
    agents = [str(a).lower() for a in (row[0] or {}).get("agents", [])] if row else []
    groups = {"gptbot": ("gptbot", "oai-searchbot"), "ccbot": ("ccbot",), "google-extended": ("google-extended",), "chatgpt-user": ("chatgpt-user",), "anthropic": ("claudebot", "claude-web", "anthropic")}
    blocked = [g for g, names in groups.items() if any(a in agents for a in names)]
    return max(0, 100 - 20 * len(blocked)), blocked


def _depth(text: str, brand: str) -> int:
    score = 0
    if re.search(r"\b\d+%|\$[\d,]+|\b\d{4}\b", text):
        score += 20
    if _MONTHS.search(text):
        score += 15
    if re.search(r"\b(CEO|founder|president|director|manager)\b", text, re.I):
        score += 15
    if len(text) > 300:
        score += 15
    if len(text) > 600:
        score += 10
    if brand and brand.lower() in text.lower():
        score += 15
    if re.search(r"\(\d{3}\)", text):
        score += 10
    return min(score, 100)


def _platform_name(value: str | None) -> str:
    """A platform as it is shown (ChatGPT), whether a run stored its key (openai) or its name."""
    from app.llm_visibility.platforms import DISPLAY

    return DISPLAY.get((value or "").lower(), value or "")


def _answer_signals(db: Session, client: Client) -> dict[str, Any] | None:
    """From the latest finished AI run: how often the answers carry the site's address, how much detail they give, whether they
    attribute sources, and how many platforms name the brand."""
    from app.models.llm_visibility import ClientLlmSettings, LlmResponse, LlmRun

    run = db.query(LlmRun).filter(LlmRun.client_id == client.id, LlmRun.status == "completed").order_by(LlmRun.started_at.desc()).first()
    if run is None:
        return None
    from app.llm_visibility.report import _valid, headline

    # The same valid answers every AI visibility figure uses: no errors, no empty answers, no prompt that already names the
    # brand. `platforms_asked` is every platform the run asked, so "of N platforms" is the run's real count, not a fixed 4.
    answered = headline(db.query(LlmResponse).filter(LlmResponse.run_id == run.id, LlmResponse.client_id == client.id).all())
    asked = sorted({_platform_name(r.platform) for r in answered})
    rows = [r for r in _valid(answered) if (r.full_response or "").strip()]
    if not rows:
        return None
    saved = db.query(ClientLlmSettings.brand_name).filter(ClientLlmSettings.client_id == client.id).scalar()
    brand = (saved or client.client_name or "").strip()
    domain = bare_domain(client.domain).lower()
    cited = sum(1 for r in rows if bool(r.url_cited) or (domain and domain in (r.full_response or "").lower()))
    attributed = sum(1 for r in rows if any(m in (r.full_response or "").lower() for m in _ATTRIBUTION))
    depth = [_depth(r.full_response or "", brand) for r in rows]
    platforms = {_platform_name(r.platform) for r in rows if r.brand_mentioned}
    by_prompt: dict[str, dict[str, Any]] = {}
    for r, d in zip(rows, depth):
        p = by_prompt.setdefault(" ".join((r.query_text or "").split()), {"answers": 0, "cited": 0, "attributed": 0, "depth": 0, "platforms": set()})
        p["answers"] += 1
        p["cited"] += bool(r.url_cited) or bool(domain and domain in (r.full_response or "").lower())
        p["attributed"] += any(m in (r.full_response or "").lower() for m in _ATTRIBUTION)
        p["depth"] += d
        p["platforms"].add(_platform_name(r.platform))
    return {
        "by_prompt": by_prompt, "platforms_all": sorted({_platform_name(r.platform) for r in rows}), "platform_answers": dict(Counter(_platform_name(r.platform) for r in rows)),
        "cited_answers": cited, "attributed_answers": attributed, "avg_depth": round(sum(depth) / len(depth)),
        "run_date": run.started_at.date().isoformat(), "answers": len(rows),
        "citation": min(100, round(cited / len(rows) * 100)), "depth": min(100, round(sum(depth) / len(depth))),
        "attribution": min(100, round(attributed / len(rows) * 100)), "graph": min(len(platforms) * 25, 100), "platforms_naming": sorted(platforms),
        "platforms_asked": asked,
    }


def _item(text: str, url: str | None = None, *, subject: str | None = None, problem: str | None = None, fix: str | None = None) -> dict[str, str | None]:
    """One thing to fix. `subject` is what it is about (a prompt, a platform), `problem` what is wrong and `fix` what to do, each in plain words.
    `text` keeps the whole sentence for anything that only reads that."""
    return {"text": text, "url": url, "subject": subject, "problem": problem, "fix": fix}


def _prompt_pages(db: Session, client: Client) -> dict[str, tuple[str, str | None]]:
    """Each watchlist prompt, with its keyword and the page that shows most for that keyword in Search Console (the page to improve)."""
    from app.models.gsc import FactGscQueryPage
    from app.models.watchlist import WatchlistKeyword
    from app.services.review_visibility import key_of

    pairs = {" ".join(p.split()): k for k, p in db.query(WatchlistKeyword.keyword, WatchlistKeyword.paired_ai_prompt).filter(WatchlistKeyword.client_id == client.id, WatchlistKeyword.paired_ai_prompt.isnot(None)) if p}
    if not pairs:
        return {}
    keys = {key_of(k) for k in pairs.values()}
    q = func.lower(func.trim(FactGscQueryPage.query))
    newest = db.query(func.max(FactGscQueryPage.date)).filter(FactGscQueryPage.client_id == client.id).scalar()
    best: dict[str, tuple[str, float]] = {}
    if newest:
        for key, url, imp in db.query(q, FactGscQueryPage.normalized_url, func.sum(FactGscQueryPage.impressions)).filter(
            FactGscQueryPage.client_id == client.id, FactGscQueryPage.date > date.fromordinal(newest.toordinal() - 90), q.in_(keys)).group_by(q, FactGscQueryPage.normalized_url):
            if float(imp or 0) > best.get(key, ("", 0.0))[1]:
                best[key] = (url, float(imp or 0))
    return {prompt: (kw, best.get(key_of(kw), (None, 0))[0]) for prompt, kw in pairs.items()}


def _geo_items(db: Session, client: Client, rows: list[Any], snaps: list[Any], answers: dict[str, Any] | None, blocked: list[str], entity_detail: dict[str, Any]) -> dict[str, list[dict[str, str | None]]]:
    """What to fix, per signal: pages for the page-level signals, prompts (with the page to improve) for the answer-based ones."""
    from app.models.gsc import FactGscQueryPage

    home = f"https://{bare_domain(client.domain)}/"
    ok = [s for s in snaps if s.status_code and 200 <= s.status_code < 300 and s.indexable and not is_pagination(s.normalized_url)]
    items: dict[str, list[dict[str, str | None]]] = {}

    with_ld = {r.normalized_url for r in rows if r.syntax == "json_ld" and not r.parse_error}
    items["schema"] = [_item("No structured data on this page", s.normalized_url, problem="The page has no structured data.", fix="Add JSON-LD markup for what the page is (Product, Article or Organization) so search and AI can read it.") for s in ok if s.normalized_url not in with_ld]
    text = " ".join(((r.schema_type or "") + " " + (r.raw_text or "")).lower() for r in rows if r.syntax == "json_ld")
    if "organization" not in text and "localbusiness" not in text:
        items["schema"].insert(0, _item("No Organization markup anywhere: add it to the homepage so the brand reads as one entity", home, problem="No Organization markup anywhere on the site.", fix="Add Organization markup (name, logo, address, phone, social profiles) to the homepage so the brand reads as one entity."))

    pages, faq_urls = _faq_pages(db, client, rows, snaps)
    items["faq"] = [
        _item(f"Shows {round(imp):,} times in Google in 90 days and has no FAQ markup" if imp is not None else "No FAQ markup on this page", u,
              problem=f"Shown {round(imp):,} times in Google in 90 days, and the page has no FAQ markup." if imp is not None else "The page has no FAQ markup.",
              fix="Add a short question and answer section for what people ask, and mark it up with FAQPage markup.")
        for u, imp in pages if u not in faq_urls
    ]

    ent = [_item("No title", s.normalized_url, problem="The page has no title.", fix="Write a title of about 55 to 62 characters that names what the page is.") for s in ok if not (s.title or "").strip()] + [_item("No meta description", s.normalized_url, problem="The page has no meta description.", fix="Write a description of 140 to 155 characters that says what the page offers.") for s in ok if not (s.description or "").strip()]
    if not entity_detail.get("about_page"):
        ent.insert(0, _item("No about page was found in the crawl", subject="The site", problem="No about page was found in the crawl.", fix="Add an About page and link it from the main menu."))
    if not entity_detail.get("contact_page"):
        ent.insert(0, _item("No contact page was found in the crawl", subject="The site", problem="No contact page was found in the crawl.", fix="Add a Contact page and link it from the main menu."))
    if not entity_detail.get("phone_in_markup"):
        ent.insert(0, _item("No phone number in the structured data: add it to the Organization markup", home, problem="No phone number in the structured data.", fix="Add the phone number to the Organization markup on the homepage."))
    if not entity_detail.get("address_in_markup"):
        ent.insert(0, _item("No address in the structured data: add it to the Organization markup", home, problem="No address in the structured data.", fix="Add the business address to the Organization markup on the homepage."))
    items["entity"] = ent

    robots = f"https://{bare_domain(client.domain)}/robots.txt"
    names = {"gptbot": "GPTBot", "ccbot": "CCBot", "google-extended": "Google-Extended", "chatgpt-user": "ChatGPT-User", "anthropic": "Anthropic's crawler"}
    items["crawler"] = [_item(f"{names.get(b, b)} is blocked in robots.txt, so that AI cannot read the site", robots, subject=names.get(b, b), problem=f"{names.get(b, b)} is blocked in robots.txt, so that AI cannot read the site.", fix=f"Remove the robots.txt rule that blocks {names.get(b, b)}, unless you chose to block it.") for b in blocked]

    for key in ("citation", "depth", "graph", "attribution"):
        items[key] = []
    if answers:
        pages = _prompt_pages(db, client)
        for prompt, p in sorted(answers["by_prompt"].items(), key=lambda kv: kv[1]["cited"] / max(1, kv[1]["answers"])):
            kw, page = pages.get(prompt, (None, None))
            n = p["answers"]
            if p["cited"] == 0:
                if page:
                    fix = f"Strengthen this page for “{kw}”: answer the question directly near the top, add specifics, and make it easy to quote."
                elif kw:
                    fix = f"No page shows for “{kw}” yet. Write a page that answers the question, then link to it from related pages."
                else:
                    fix = "Add or strengthen a page that answers this question directly."
                items["citation"].append(_item(f"“{prompt}”: none of {n} answers carry the site's address", page, subject=f"“{prompt}”", problem=f"None of {n} AI answers carry the site's address.", fix=fix))
        for prompt, p in sorted(answers["by_prompt"].items(), key=lambda kv: kv[1]["depth"] / max(1, kv[1]["answers"]))[:25]:
            kw, page = pages.get(prompt, (None, None))
            avg = round(p["depth"] / max(1, p["answers"]))
            if avg < 50:
                items["depth"].append(_item(f"“{prompt}”: answers give little specific detail ({avg} of 100)", page, subject=f"“{prompt}”", problem=f"The answers give little specific detail ({avg} of 100).",
                                            fix="Add specifics to the page that answers it: numbers, ingredients or specifications, comparisons and named sources." if page else "Write or expand a page with specifics: numbers, ingredients or specifications, comparisons and named sources."))
        for prompt, p in answers["by_prompt"].items():
            if p["attributed"] == 0:
                kw, page = pages.get(prompt, (None, None))
                items["attribution"].append(_item(f"“{prompt}”: no answer attributes a source", page, subject=f"“{prompt}”", problem="No AI answer names a source for what it says.",
                                                  fix="Make the page easy to cite: say who stands behind the claims, add dates and sources, and use a clear title."))
        from app.llm_visibility.platforms import DISPLAY

        asked = set(answers["platforms_all"])
        for platform in sorted(set(DISPLAY.values()) | asked):
            if platform in answers["platforms_naming"]:
                continue
            if platform in asked:
                items["graph"].append(_item(f"{platform} answered {answers['platform_answers'].get(platform, 0)} times and never named the brand: it may not know the brand as an entity yet", subject=platform,
                                            problem=f"{platform} answered {answers['platform_answers'].get(platform, 0)} times and never named the brand, so it may not know the brand yet.",
                                            fix="Add Organization markup and keep the brand's name, description and profiles the same everywhere, then earn mentions on sites it reads."))
            else:
                items["graph"].append(_item(f"{platform} gave no usable answer in the latest run (no key set, or every call failed), so it cannot count toward this score", subject=platform,
                                            problem=f"{platform} gave no usable answer in the latest run, so it cannot count toward this score.", fix=f"Check that the key for {platform} is set, then run LLM visibility again."))
    return items


def _geo_with_items(db: Session, client: Client) -> tuple[dict[str, Any], dict[str, list[dict[str, str | None]]]]:
    rows = db.query(FactCrawlPageSchema).filter(FactCrawlPageSchema.client_id == client.id).all()
    snaps = db.query(FactCrawlPageSnapshot).filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY).all()
    schema, schema_detail = _schema_signal(rows)
    entity, entity_detail = _entity_signal(db, client, rows, snaps)
    crawler, blocked = _crawler_signal(db, client)
    answers = _answer_signals(db, client)
    faq_pages = _faq_pages(db, client, rows, snaps)
    signals = [
        {"key": "schema", "label": "Structured data", "weight": GEO_WEIGHTS["schema"], "score": schema, "measured": True, "detail": schema_detail, "note": "Read from every crawled page, not only the homepage."},
        {"key": "faq", "label": "FAQ markup", "weight": GEO_WEIGHTS["faq"], "score": _faq_signal(*faq_pages), "measured": True, "detail": {"pages": len(faq_pages[0]), "with_markup": sum(1 for u, _ in faq_pages[0] if u in faq_pages[1])}, "note": "Page by page: the share of the 25 pages Google shows most that carry FAQPage markup."},
        {"key": "entity", "label": "Entity clarity", "weight": GEO_WEIGHTS["entity"], "score": entity, "measured": True, "detail": entity_detail, "note": "Titles and descriptions by share of pages; phone and address from the markup."},
        {"key": "crawler", "label": "AI-crawler access", "weight": GEO_WEIGHTS["crawler"], "score": crawler, "measured": True, "detail": {"blocked": blocked}, "note": "20 points off for each of GPTBot, CCBot, Google-Extended, ChatGPT-User and Anthropic blocked in robots.txt."},
    ]
    for key, label, note in (
        ("citation", "Citation", "Valid answers (no errors, empty answers or prompts that name the brand) that carry the site's address."),
        ("depth", "Content depth", "How much specific detail the answers give."),
        ("graph", "Knowledge graph presence", "25 points for each platform that names the brand (4 platforms is full marks)."),
        ("attribution", "Source attribution", "Answers that attribute their sources."),
    ):
        signals.append({"key": key, "label": label, "weight": GEO_WEIGHTS[key], "score": answers[key] if answers else None, "measured": answers is not None, "detail": {}, "note": note})
    items = _geo_items(db, client, rows, snaps, answers, blocked, entity_detail)
    summaries: dict[str, str] = {}
    if answers:
        from app.llm_visibility.platforms import DISPLAY

        n = answers["answers"]
        summaries["citation"] = f"{answers['cited_answers']} of {n} answers carry the site's address."
        summaries["depth"] = f"Average detail across {n} answers: {answers['avg_depth']} of 100."
        summaries["attribution"] = f"{answers['attributed_answers']} of {n} answers attribute a source."
        every = sorted(set(DISPLAY.values()) | set(answers["platforms_all"]))
        summaries["graph"] = "; ".join(
            f"{p}: " + ("names the brand" if p in answers["platforms_naming"] else "never names the brand" if p in answers["platforms_all"] else "no usable answer")
            for p in every
        ) + "."
    items_by_signal: dict[str, list[dict[str, str | None]]] = {}
    for sig in signals:
        sig["summary"] = summaries.get(sig["key"])
        found = items.get(sig["key"], []) if sig["measured"] else []
        items_by_signal[sig["key"]] = found
        sig["items"] = found[:URLS_KEPT]
        sig["affected"] = len(found)
    measured = [s for s in signals if s["measured"]]
    weight = sum(s["weight"] for s in measured)
    score = round(sum(s["weight"] * s["score"] for s in measured) / weight) if weight else 0
    public = {k: v for k, v in (answers or {}).items() if k != "by_prompt"} or None
    return {"score": score, "grade": grade(score), "signals": signals, "answers": public, "partial": len(measured) < len(signals)}, items_by_signal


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
        problem = "This page returns HTTP 200 OK but is marked non-indexable (noindex or canonicalized elsewhere)."
        fix = "Remove the noindex directive or fix the canonical tag if this page should rank; otherwise remove internal links to it."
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
            preview = ", ".join(_path(u) for u in broken_targets[:3])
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
) -> dict[str, Any]:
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
        })
    by_page.sort(key=lambda p: (-p["issue_count"], -SEVERITY_RANK[p["highest_severity"]], p["url"]))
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
        pages_issues[from_url].append(_seo_issue("links", label=seo_labels.get("links"), broken_targets=broken_targets))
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

    return _assemble_page_views(pages_issues, site_wide)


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
    return {"date": row[0], "pages": row[1], "limit": limit, "hit_limit": row[1] >= limit}


def build(db: Session, client: Client) -> dict[str, Any] | None:
    """Both scores from the crawl held now, or None if the site has not been crawled."""
    info = _crawl_info(db, client)
    if info is None:
        return None
    seo_payload, seo_findings = _seo_with_findings(db, client, info["date"])
    geo_payload, geo_items = _geo_with_items(db, client)
    page_views = _build_page_views(seo_payload, seo_findings, geo_payload, geo_items)
    return {
        "crawl": {"date": info["date"].isoformat(), "pages": info["pages"], "limit": info["limit"], "hit_limit": info["hit_limit"]},
        "seo": seo_payload,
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
    sets = {c["key"]: set(c["urls"]) for c in (payload or {}).get("seo", {}).get("checks", [])}
    for sig in (payload or {}).get("geo", {}).get("signals", []):
        sets[f"geo:{sig['key']}"] = {f"{i.get('url') or ''}|{i['text']}" for i in sig.get("items") or []}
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
    # A month saved before Phase 2 fields existed is rebuilt from the same crawl when that crawl is still active.
    if info is not None and _month_of(info["date"]) == month and (row is None or not over or _payload_needs_upgrade(row.payload)):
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
    if prev is not None:
        now_sets, was_sets = _issue_sets(payload), _issue_sets(prev.payload)
        labels = {c["key"]: c["label"] for c in payload["seo"]["checks"]}
        labels.update({f"geo:{x['key']}": f"GEO: {x['label']}" for x in payload["geo"]["signals"]})
        for key, urls in now_sets.items():
            if key not in was_sets:
                continue  # a check that did not exist last month has nothing to compare with: every URL would read as new
            new, fixed = sorted(urls - was_sets.get(key, set())), sorted(was_sets.get(key, set()) - urls)
            if new or fixed:
                changes.append({"key": key, "label": labels[key], "new": new[:50], "fixed": fixed[:50], "new_count": len(new), "fixed_count": len(fixed)})
    locked = over
    return {
        **payload, "month": month, "locked": locked, "crawl_date": row.crawl_date.isoformat(),
        "previous": {"month": prev.month, "seo": prev.payload["seo"]["score"], "geo": prev.payload["geo"]["score"], "crawl_date": prev.crawl_date.isoformat()} if prev is not None else None,
        "changes": changes,
    }
