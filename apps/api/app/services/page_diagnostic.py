"""Diagnose a page against the search it ranks for.

The operator ticks a (search, page) pair on the Decision engine list. This reads that one
page live, builds the same facts the site crawl would, runs the tool's existing Visibility
rules on it, and reports three separate things:

- *prescriptions*: rules that fired, exactly as the catalog states them;
- *not judged*: rules that did not fire, with the reason, because "no action" and "this
  could not be checked" are different answers and the second must not read as the first;
- *observations*: plain facts about the page (is the search in the title, is it noindex,
  how its click-through compares with the benchmark). They are not recommendations: the
  catalog is explicit that an exact phrase missing from a page is not a content gap.

Only pages on the client's own domain are read, and only through the crawler's
public-addresses-only transport.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from app.decisions import action_context as ac
from app.decisions import serp_intent
from app.decisions.action_context import OUTCOME_NAMES, crawl_outcome
from app.decisions.catalog import VISIBILITY_ACTIONS, PageFacts, SectionFacts, _mentions
from app.decisions.checklists import checklist_for
from app.decisions.ctr_curve import expected_ctr_percent
from app.decisions.page_targets import LinkDonor
from app.decisions.provisional import FOCUS_ORDER_REASONS, order_by_focus
from app.decisions.provisional import suggest as provisional_suggest
from app.decisions.provisional import _tokens, suggest_leads, suggest_traffic
from app.decisions.slots import Prescription
from app.decisions.targets import Candidate, ScoredCandidate
from app.ingestion.crawler.fetch import BOT_NAME, REFUSAL_STATUSES, challenge_reason
from app.ingestion.crawler.fetch import USER_AGENT as CRAWLER_USER_AGENT
from app.ingestion.crawler.parse import _NOINDEX, ParsedPage, parse_page
from app.ingestion.crawler.safe_http import PublicOnlyTransport
from app.services.page_eligibility import classify_page_url
from app.services.target_signals import _declares_faq, _entity_properties, _has_faq_section

MAX_BODY_BYTES = 3_000_000
TIMEOUT_SECONDS = 20.0
#: One name for the site crawl and this reader, so a host has one thing to allow and a page is not refused by one and read by the other.
USER_AGENT = CRAWLER_USER_AGENT

#: Why a rule that returned nothing returned nothing, in terms of what this reader cannot see.
_NOT_JUDGED = {
    "v6_rehoming": (
        "V-6",
        "Wrong page ranks",
        "Can't tell yet whether the wrong page ranks for this search. That needs the page that should own the "
        "search to be chosen, and this tool doesn't hold that yet.",
    ),
    "v7_mark_up_the_faq": ("V-7", "Mark up the FAQ", None),
    "v5_add_an_extractable_structure": (
        "V-5",
        "Add something an answer engine can lift",
        "Needs to know whether an AI answer or a featured snippet shows for this search, which isn't collected for this client yet.",
    ),
    "v4_internal_links": (
        "V-4",
        "Add internal links",
        "Needs the crawl of the whole site, to see which pages link here and compare with the site's typical page. "
        "That crawl hasn't completed for this client.",
    ),
}


class PageUnreadable(Exception):
    """The page could not be fetched: off the client's site, not public, an error, or too slow."""


@dataclass
class Fetched:
    status: int
    final_url: str
    headers: dict[str, str]
    body: str
    #: What was asked for, who asked, when, and how much came back: the record of where every finding on the page comes from.
    requested_url: str = ""
    user_agent: str = ""
    fetched_at: str = ""
    size: int = 0
    #: "live" for a page our reader fetched; "crawl" when the host blocked our reader and this is what the site crawl last saw. A person is always told which.
    source: str = "live"
    source_note: str = ""
    #: Counts the crawl measured over the whole page, which the short rebuilt page cannot show.
    word_count: int | None = None
    conversion_elements: int | None = None
    #: For a page rebuilt from the crawl: what the live read came back as (an `action_context` outcome), and the crawl's date.
    live_outcome: str = ""
    crawl_date: str = ""


def _host(value: str) -> str:
    host = (urlsplit(value if "//" in value else f"//{value}").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


async def _fetch(url: str) -> Fetched:
    async with httpx.AsyncClient(
        transport=PublicOnlyTransport(),
        follow_redirects=True,
        max_redirects=3,
        timeout=TIMEOUT_SECONDS,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
    ) as client:
        response = await client.get(url)
        raw = response.content[:MAX_BODY_BYTES]
        return Fetched(
            status=response.status_code,
            final_url=str(response.url),
            headers={k.lower(): v for k, v in response.headers.items()},
            body=raw.decode(response.encoding or "utf-8", errors="replace"),
            requested_url=url,
            user_agent=USER_AGENT,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            size=len(raw),
        )


def read_page(url: str, client_domain: str, fetch: Callable[[str], Awaitable[Fetched]] = _fetch) -> Fetched:
    """Fetch one page of the client's own site."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise PageUnreadable("That is not a web address.")
    if _host(url) != _host(client_domain):
        raise PageUnreadable("That page is not on this client's website, so it is not read.")
    try:
        found = asyncio.run(fetch(url))
    except httpx.TooManyRedirects as exc:
        raise PageUnreadable("The page redirects too many times.") from exc
    except httpx.TimeoutException as exc:
        raise PageUnreadable("The page took too long to answer.") from exc
    except httpx.HTTPError as exc:
        raise PageUnreadable(f"The page could not be fetched: {exc}") from exc
    if _host(found.final_url) != _host(client_domain):
        raise PageUnreadable("The page redirects off this client's website, so it is not read.")
    return found


def parse_fetched(fetched: Fetched) -> ParsedPage:
    """The page parsed. A page rebuilt from the crawl keeps the counts the crawl measured over the whole page."""
    parsed = parse_page(url=fetched.final_url, body=fetched.body, headers=fetched.headers)
    if fetched.word_count is not None:
        parsed.word_count = fetched.word_count
    if fetched.conversion_elements is not None:
        parsed.conversion_elements = fetched.conversion_elements
    return parsed


# ── facts ────────────────────────────────────────────────────────────────────


def facts_from(url: str, parsed: ParsedPage, links: dict[str, Any] | None = None) -> PageFacts:
    """What the catalog reads about a page, from a page parsed live.

    Link counts come from the site crawl when there is one. Without it they are left at
    "unknown": a single page cannot say how many pages link to it, and the internal-links
    rule treats unknown as "cannot judge", never as "has none".
    """
    sections = parsed.sections or []
    faq_schema = any(_declares_faq(block.raw) for block in parsed.schema_blocks if block.raw is not None)
    entities: set[str] = set()
    for block in parsed.schema_blocks:
        if block.raw is not None:
            entities |= _entity_properties(block.raw)
    return PageFacts(
        url=url,
        title=parsed.title or None,
        description=parsed.description or None,
        headings=tuple(s.heading for s in sections),
        crawled=True,
        headings_known=True,
        faq_questions=tuple(parsed.faq_questions),
        entity_properties=frozenset(entities),
        has_faq_section=_has_faq_section([{"heading": s.heading} for s in sections]),
        has_faq_schema=faq_schema,
        sections=tuple(
            SectionFacts(heading=s.heading, has_table=s.has_table, has_list=s.has_list, has_stat=s.has_stat, level=s.level)
            for s in sections
        ),
        inbound_editorial_links=int(links["inbound"]) if links else 0,
        site_median_links=float(links["median"]) if links else 0.0,
        page_type=classify_page_url(url).page_type.value,
        # Pages on the same topic that are known not to link here yet. Without a crawl there is
        # no way to know, so none are offered to the rule.
        link_donors=tuple(
            LinkDonor(url=d["url"], anchor=d["query"], clicks=float(d.get("clicks") or 0))
            for d in (links["sources_without_link"] if links else [])
        ),
    )


def _scored(search: str, url: str, position: float, gain: float, page_type: str | None) -> ScoredCandidate:
    return ScoredCandidate(
        candidate=Candidate(
            keyword=search,
            target_url=url,
            ranking_url=url,
            position=position,
            volume=None,
            target_page_type=page_type,
            serp_features=frozenset(),
            serp_pulled=False,
        ),
        score=gain,
        factors={},
    )


def _prescription(p: Prescription) -> dict[str, Any]:
    out = asdict(p)
    out["branch"] = p.branch.value
    return out


def _why_v4_did_not_fire(links: dict[str, Any]) -> str:
    """Judged from the crawl, so the answer is a fact about the page and not a missing input."""
    n, m, day = links["inbound"], links["median"], links["date"]
    if not links.get("in_crawl"):
        return f"The crawl of {day} did not reach this page, so its links could not be counted."
    if n >= m:
        return (
            f"Judged from the crawl of {day}: {n} in-content {'link points' if n == 1 else 'links point'} here, against a site "
            f"median of {m:g}. It is not under-linked by the site's own measure."
        )
    return (
        f"Judged from the crawl of {day}: {n} in-content links here against a median of {m:g}, but no page on the same "
        "topic that lacks a link to it was found, so there is no one to ask for a link."
    )


# ── observations ─────────────────────────────────────────────────────────────


def received(fetched: Fetched) -> str:
    """One line saying exactly what our reader was served, for every finding to stand on."""
    if fetched.source != "live":
        return fetched.source_note
    when = ""
    if fetched.fetched_at:
        try:
            when = f" on {datetime.fromisoformat(fetched.fetched_at):%b %d, %Y at %H:%M} UTC"
        except ValueError:
            when = ""
    who = f" by {fetched.user_agent}" if fetched.user_agent else ""
    size = f", {fetched.size / 1024:.0f} KB" if fetched.size else ""
    return f"{fetched.final_url} answered HTTP {fetched.status}{size}{when} when requested{who}"


_CAVEAT = "This is the page as our reader was served it, which can differ from what Google or a visitor sees."


def unreadable_reason(fetched: Fetched, parsed: ParsedPage) -> str | None:
    """Why this response is not the page, when it is not: a host's bot check, or nothing readable at all.

    A response like that says nothing about the page, so nothing is judged from it. Reading a bot check as a page is how a live home page was
    reported as noindex with no title and no words.
    """
    who = challenge_reason(fetched.status, fetched.headers, fetched.body[:3000])
    if who:
        return f"The site answered our reader with {who} instead of the page."
    if fetched.source == "live" and fetched.status in REFUSAL_STATUSES:
        # Who asked, not what the page is. Read as a page, this was a live services page reviewed as "403 Forbidden", three words, no way to enquire.
        return (
            f"The site refused our reader (HTTP {fetched.status}). That is a host turning a bot away, "
            f"not proof the page is broken: open it in a browser to check, and ask the host to allow {BOT_NAME}."
        )
    if fetched.status < 400 and not parsed.title and not parsed.h1 and parsed.word_count == 0:
        return f"The response had no title, no heading and no text ({fetched.size or len(fetched.body):,} bytes), so it is not a readable page."
    return None


def outcome_of(fetched: Fetched, parsed: ParsedPage) -> dict[str, Any]:
    """What the read came back as, in one category, and which copy of the page every finding stands on.

    A page rebuilt from the crawl keeps the live read's outcome: the crawl's copy is evidence, but it is older
    and partial, and the live refusal is still a fact about the site.
    """
    if fetched.source != "live":
        kind = fetched.live_outcome or "other"
        return {"outcome": kind, "outcome_name": OUTCOME_NAMES[kind], "evidence_source": "crawl", "crawl_date": fetched.crawl_date or None, "usable": True}
    challenged = challenge_reason(fetched.status, fetched.headers, fetched.body[:3000]) is not None
    empty = fetched.status < 400 and not parsed.title and not parsed.h1 and parsed.word_count == 0
    kind = crawl_outcome(status=fetched.status, challenged=challenged, empty=empty)
    return {"outcome": kind, "outcome_name": OUTCOME_NAMES[kind], "evidence_source": "live", "crawl_date": None, "usable": kind == "read"}


def _failed_read(error: str) -> dict[str, Any]:
    kind = crawl_outcome(status=None, error=error)
    return {"outcome": kind, "outcome_name": OUTCOME_NAMES[kind], "evidence_source": "none", "crawl_date": None, "usable": False}


def read_record(fetched: Fetched) -> dict[str, Any]:
    """What came back, shown beside any finding that could not be made: status, the headers that matter, size, and the first words of the body."""
    keep = ("server", "content-type", "x-robots-tag", "location", "sg-captcha", "cf-mitigated")
    head = " ".join(fetched.body[:400].split())
    return {
        "requested_url": fetched.requested_url or None, "final_url": fetched.final_url, "status": fetched.status, "user_agent": fetched.user_agent or None, "fetched_at": fetched.fetched_at or None,
        "source": fetched.source, "bytes": fetched.size or len(fetched.body), "headers": {k: fetched.headers[k] for k in keep if k in fetched.headers}, "body_starts": head,
    }


def _blocked_notes(reason: str, fetched: Fetched) -> list[dict[str, str]]:
    return [{
        "level": "note",
        "text": f"Could not read the page: {reason} Nothing about it is judged from this.",
        "how": f"{received(fetched)}. The start of what came back is shown under “What we received”. Open the page in Search Console's URL Inspection to see what Google sees.",
    }]


def _robots_how(parsed: ParsedPage, fetched: Fetched) -> str:
    found = "; ".join(f"the {r['source']} says “{r['value']}”" for r in parsed.robots_sources if _NOINDEX.search(r["value"])) or "a robots directive"
    return f"From {found}. {received(fetched)}. {_CAVEAT}"


def observations(search: str, parsed: ParsedPage, fetched: Fetched, row: dict[str, Any]) -> list[dict[str, str]]:
    """Facts about the page. Problems first; none of them is a prescription."""
    found: list[dict[str, str]] = []
    blocked = unreadable_reason(fetched, parsed)
    if blocked:
        return _blocked_notes(blocked, fetched)

    def add(level: str, text: str, how: str = "") -> None:
        found.append({"level": level, "text": text, "how": how or f"Read from the page's HTML. {received(fetched)}."})

    if fetched.status >= 400:
        add("problem", f"The page answers with an error ({fetched.status}).", f"{received(fetched)}.")
    if parsed.meta_noindex:
        add("problem", "The page is marked noindex, so Google is told not to show it.", _robots_how(parsed, fetched))
    if parsed.says_not_found:
        add("problem", "The page says it is not found while returning a normal response.", f"From the page's title “{parsed.title}” and main heading “{parsed.h1}”. {received(fetched)}.")
    canonical = parsed.canonical_url
    if canonical and urlsplit(canonical).path.rstrip("/") != urlsplit(fetched.final_url).path.rstrip("/"):
        add("problem", f"The page's canonical points elsewhere ({canonical}), so Google may rank that address instead.", f"From the page's canonical link tag: {parsed.canonical_raw}. {received(fetched)}.")

    where = [
        name
        for name, present in (
            ("the title", _mentions(search, parsed.title)),
            ("the meta description", _mentions(search, parsed.description)),
            ("the main heading", _mentions(search, parsed.h1)),
            ("a subheading", any(_mentions(search, s.heading) for s in parsed.sections)),
        )
        if present
    ]
    if where:
        add("ok", f"“{search}” appears in {', '.join(where)}.")
    else:
        add("note", f"“{search}” does not appear as a phrase in the title, description, main heading or any subheading. "
                    "That alone is not a content gap: the page may answer it in other words.")

    impressions, clicks = row["impressions"], row["clicks"]
    if impressions >= 100:
        actual = clicks / impressions * 100
        expected = expected_ctr_percent(float(row["position"]))
        ratio = actual / expected if expected else 0
        verdict = "well under" if ratio < 0.5 else "under" if ratio < 0.9 else "in line with" if ratio <= 1.1 else "above"
        add("note", f"Click-through is {actual:.1f}% against {expected:.1f}% expected at position {row['position']:.1f}: {verdict} the benchmark.")
    else:
        add("note", f"Only {impressions} impressions, so click-through is not read against the benchmark.")

    add("note", f"{parsed.word_count:,} words, {len(parsed.sections)} headed sections, {len(parsed.faq_questions)} FAQ questions, "
                f"{parsed.conversion_elements} conversion elements.")
    return found


# ── the diagnostic ───────────────────────────────────────────────────────────


def diagnose(
    *,
    search: str,
    url: str,
    row: dict[str, Any],
    client_domain: str,
    fetch: Callable[[str], Awaitable[Fetched]] = _fetch,
    evidence: dict[str, Any] | None = None,
    focus: str | None = None,
    signals: dict[str, Any] | None = None,
    site_urls: list[str] | None = None,
    style_notes: str | None = None,
    page_history: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One (search, page) pair, read live. `row` carries the pair's numbers from the candidate list.

    `evidence` is what Search Console knows about the page (its other searches, competing pages,
    topical pages that could link to it). Without it, the unconfirmed suggestions are left out.
    """
    active_focus = focus or "visibility"
    result: dict[str, Any] = {
        "search": search,
        "page": url,
        "position": row["position"],
        "impressions": row["impressions"],
        "clicks": row["clicks"],
        "focus": active_focus,
        "focus_order_reason": FOCUS_ORDER_REASONS.get(active_focus),
        "read": {"ok": False, "status": None, "error": None, "at": datetime.now(timezone.utc).isoformat()},
        "observations": [],
        "prescriptions": [],
        "not_judged": [],
        "suggestions": [],
        "skipped_suggestions": [],
    }
    if page_history is not None:
        result["page_history"] = page_history
    try:
        fetched = read_page(url, client_domain, fetch)
    except PageUnreadable as exc:
        result["read"]["error"] = str(exc)
        result["read"].update(_failed_read(str(exc)))
        return result

    result["read"].update(ok=True, status=fetched.status, final_url=fetched.final_url, received=read_record(fetched))
    if fetched.source != "live":
        result["read"]["source"], result["read"]["source_note"] = fetched.source, fetched.source_note
    parsed = parse_fetched(fetched)
    result["read"].update(outcome_of(fetched, parsed))
    blocked = unreadable_reason(fetched, parsed)
    if blocked:
        result["read"]["blocked"] = blocked
        result["observations"] = _blocked_notes(blocked, fetched)
        result["not_judged"] = [
            {"action_id": _NOT_JUDGED[a.__name__][0], "name": _NOT_JUDGED[a.__name__][1], "reason": "The page could not be read, so it was not judged."}
            for a in VISIBILITY_ACTIONS
            if a.__name__ in _NOT_JUDGED
        ]
        return result
    crawl_links = (evidence or {}).get("crawl")
    facts = facts_from(url, parsed, crawl_links)
    scored = _scored(search, url, float(row["position"]), float(row.get("expected_extra_clicks") or 0), facts.page_type)

    if fetched.status >= 400:
        result["observations"] = observations(search, parsed, fetched, row)
        result["not_judged"] = [
            {"action_id": _NOT_JUDGED[a.__name__][0], "name": _NOT_JUDGED[a.__name__][1], "reason": "The page did not load, so it could not be checked."}
            for a in VISIBILITY_ACTIONS
            if a.__name__ in _NOT_JUDGED
        ]
        return result

    for action in VISIBILITY_ACTIONS:
        info = _NOT_JUDGED.get(action.__name__)
        fired = action(scored, facts)
        if fired is not None:
            result["prescriptions"].append(_prescription(fired))
            continue
        action_id, name, reason = info or (action.__name__, action.__name__, "No reason recorded.")
        if action.__name__ == "v4_internal_links" and crawl_links:
            reason = _why_v4_did_not_fire(crawl_links)
        if action.__name__ == "v7_mark_up_the_faq":
            reason = (
                "The page already has FAQ markup." if facts.has_faq_schema
                else "The page has no FAQ section, so there are no questions to mark up."
            )
        result["not_judged"].append({"action_id": action_id, "name": name, "reason": reason})

    schema_types = sorted({b.schema_type for b in parsed.schema_blocks if b.schema_type})
    resolved_signals = signals if signals is not None else (evidence or {}).get("signals")
    resolved_urls = site_urls if site_urls is not None else (evidence or {}).get("site_urls")
    kind = ac.classify_page(url, schema_types=schema_types, title=parsed.title, h1=parsed.h1)
    intent = (resolved_signals or {}).get("reading") or serp_intent.not_read()
    fit = ac.compatibility(intent, kind)
    template = ac.template_of(url, kind["type"], resolved_urls)
    page_facts = {
        "title": facts.title,
        "description": facts.description,
        "h1": parsed.h1,
        "word_count": parsed.word_count,
        "schema_types": schema_types,
        # Words of the search the page does not use anywhere we read: its title, description, headings and the paragraph under each.
        "search_terms_missing": sorted(
            _tokens(search) - _tokens(" ".join([parsed.title or "", parsed.description or "", parsed.h1 or ""] + [f"{sec.heading} {sec.first_paragraph}" for sec in parsed.sections]))
        ),
        "has_faq": facts.has_faq_section or facts.has_faq_schema,
        "conversion_elements": parsed.conversion_elements,
        "contact_only_in_footer": parsed.contact_only_in_footer,
        # The page as an outline, for setting beside the pages that are winning for the term.
        "outline": {
            "title": parsed.title, "h1": parsed.h1, "word_count": parsed.word_count,
            "sections": [{"heading": sec.heading, "text": " ".join(sec.first_paragraph.split())[:220], "has_table": sec.has_table, "has_list": sec.has_list, "has_stat": sec.has_stat} for sec in parsed.sections[:25]],
            "schema_types": schema_types,
            "faq_questions": len(parsed.faq_questions), "faq_list": [" ".join(q.split())[:200] for q in parsed.faq_questions[:15]],
            "conversion_elements": parsed.conversion_elements,
        },
    }
    checklist = checklist_for(kind["type"], page_facts, focus=active_focus)

    result["observations"] = observations(search, parsed, fetched, row)
    if evidence is not None:
        found = provisional_suggest(
            search=search,
            url=url,
            row=row,
            parsed=parsed,
            facts=facts,
            evidence=evidence,
            intent=intent,
            page_type=kind,
            fit=fit,
            serp_questions=(resolved_signals or {}).get("questions"),
            focus=active_focus,
        )
        result["suggestions"], result["skipped_suggestions"] = found["suggestions"], found["skipped"]
        result["ideas"] = found.get("ideas") or []
        # A rule that fired already says it; the unconfirmed version of the same advice would repeat it.
        if any(p["action_id"] == "V-4" for p in result["prescriptions"]):
            result["suggestions"] = [g for g in result["suggestions"] if g["id"] != "S-4"]
    result["prescriptions"] = order_by_focus(result["prescriptions"], active_focus)
    result["page_facts"] = page_facts
    result["context"] = {
        "intent": intent,
        "page_type": kind,
        "fit": fit,
        "template": template,
        "checklist": checklist,
        "style_notes": style_notes,
    }
    return result


def diagnose_page(
    *,
    focus: str,
    url: str,
    client_domain: str,
    fetch: Callable[[str], Awaitable[Fetched]] = _fetch,
    evidence: dict[str, Any],
    signals: dict[str, Any] | None = None,
    site_urls: list[str] | None = None,
    style_notes: str | None = None,
    page_history: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A page picked from the Traffic or Leads list (or unsearched Visibility page), read live."""
    result: dict[str, Any] = {
        "search": evidence.get("search") or "(page)",
        "page": url,
        "focus": focus,
        "focus_order_reason": FOCUS_ORDER_REASONS.get(focus),
        "read": {"ok": False, "status": None, "error": None, "at": datetime.now(timezone.utc).isoformat()},
        "observations": [],
        "prescriptions": [],
        "not_judged": [],
        "suggestions": [],
        "skipped_suggestions": [],
        "evidence": evidence.get("summary"),
    }
    if page_history is not None:
        result["page_history"] = page_history
    try:
        fetched = read_page(url, client_domain, fetch)
    except PageUnreadable as exc:
        result["read"]["error"] = str(exc)
        result["read"].update(_failed_read(str(exc)))
        return result

    result["read"].update(ok=True, status=fetched.status, final_url=fetched.final_url, received=read_record(fetched))
    if fetched.source != "live":
        result["read"]["source"], result["read"]["source_note"] = fetched.source, fetched.source_note
    parsed = parse_fetched(fetched)
    result["read"].update(outcome_of(fetched, parsed))
    blocked = unreadable_reason(fetched, parsed)
    if blocked:
        result["read"]["blocked"] = blocked
        result["observations"] = _blocked_notes(blocked, fetched)
        return result

    notes: list[dict[str, str]] = []
    html = f"Read from the page's HTML. {received(fetched)}."
    if fetched.status >= 400:
        notes.append({"level": "problem", "text": f"The page answers with an error ({fetched.status}).", "how": f"{received(fetched)}."})
    if parsed.meta_noindex:
        notes.append({"level": "problem", "text": "The page is marked noindex, so Google is told not to show it.", "how": _robots_how(parsed, fetched)})
    canonical = parsed.canonical_url
    if canonical and urlsplit(canonical).path.rstrip("/") != urlsplit(fetched.final_url).path.rstrip("/"):
        notes.append({"level": "problem", "text": f"The page's canonical points elsewhere ({canonical}), so Google may rank that address instead.", "how": f"From the page's canonical link tag: {parsed.canonical_raw}. {received(fetched)}."})
    if parsed.says_not_found:
        notes.append({"level": "problem", "text": "The page says it is not found while returning a normal response.", "how": f"From the page's title “{parsed.title}” and main heading “{parsed.h1}”. {received(fetched)}."})
    notes.append({"level": "note", "text": f"Title: “{parsed.title}”. Main heading: “{parsed.h1}”.", "how": html})
    notes.append({"level": "note", "text": f"{parsed.word_count:,} words, {len(parsed.sections)} headed sections, {parsed.conversion_elements} conversion elements.", "how": f"Counted in the page's HTML after scripts and styles are removed. {received(fetched)}."})
    result["observations"] = notes

    schema_types = sorted({b.schema_type for b in parsed.schema_blocks if b.schema_type})
    resolved_signals = signals if signals is not None else evidence.get("signals")
    resolved_urls = site_urls if site_urls is not None else evidence.get("site_urls")
    kind = ac.classify_page(url, schema_types=schema_types, title=parsed.title, h1=parsed.h1)
    intent = (resolved_signals or {}).get("reading") or serp_intent.not_read()
    fit = ac.compatibility(intent, kind)
    template = ac.template_of(url, kind["type"], resolved_urls)
    facts = facts_from(url, parsed, evidence.get("crawl"))
    outline_sections = [
        {
            "heading": sec.heading,
            "text": " ".join(sec.first_paragraph.split())[:220],
            "has_table": sec.has_table,
            "has_list": sec.has_list,
            "has_stat": sec.has_stat,
        }
        for sec in parsed.sections[:25]
    ]
    page_facts = {
        "title": facts.title,
        "description": facts.description,
        "h1": parsed.h1,
        "word_count": parsed.word_count,
        "schema_types": schema_types,
        "sections": outline_sections,
        "has_faq": facts.has_faq_section or facts.has_faq_schema,
        "conversion_elements": parsed.conversion_elements,
        "contact_only_in_footer": parsed.contact_only_in_footer,
        "outline": {
            "title": parsed.title,
            "h1": parsed.h1,
            "word_count": parsed.word_count,
            "sections": outline_sections,
            "schema_types": schema_types,
            "faq_questions": len(parsed.faq_questions),
            "faq_list": [" ".join(q.split())[:200] for q in parsed.faq_questions[:15]],
            "conversion_elements": parsed.conversion_elements,
        },
    }
    checklist = checklist_for(kind["type"], page_facts, focus=focus)
    result["page_facts"] = page_facts
    result["context"] = {
        "intent": intent,
        "page_type": kind,
        "fit": fit,
        "template": template,
        "checklist": checklist,
        "style_notes": style_notes,
    }

    if fetched.status < 400:
        if focus == "traffic":
            found = suggest_traffic(lost=evidence.get("lost") or [], unit=evidence.get("unit"))
            suggestions = list(found["suggestions"])
            skipped = list(found["skipped"])
            if evidence.get("ctr_row"):
                extra = provisional_suggest(
                    search=evidence.get("search") or "",
                    url=url,
                    row=evidence["ctr_row"],
                    parsed=parsed,
                    facts=facts,
                    evidence=evidence,
                    intent=intent,
                    page_type=kind,
                    fit=fit,
                    serp_questions=(resolved_signals or {}).get("questions"),
                    focus=focus,
                )
                seen_ids = {s["id"] for s in suggestions}
                suggestions.extend(s for s in extra["suggestions"] if s["id"] not in seen_ids)
            elif isinstance(evidence.get("faq_link"), dict):
                suggestions.append(evidence["faq_link"])
            result["suggestions"], result["skipped_suggestions"] = order_by_focus(suggestions, focus), skipped
        elif focus == "leads":
            found = suggest_leads(
                row=evidence.get("row"),
                site=evidence.get("site") or {},
                path=evidence.get("path") or {},
                parsed=parsed,
                noun=evidence.get("noun") or {"singular": "lead", "plural": "leads"},
                focus=focus,
            )
            suggestions = list(found["suggestions"])
            if isinstance(evidence.get("faq_link"), dict):
                suggestions.append(evidence["faq_link"])
            result["suggestions"], result["skipped_suggestions"] = order_by_focus(suggestions, focus), found["skipped"]
        else:
            row = evidence.get("ctr_row") or evidence.get("row") or {"position": 0, "impressions": 0, "clicks": 0}
            found = provisional_suggest(
                search=evidence.get("search") or "",
                url=url,
                row=row,
                parsed=parsed,
                facts=facts,
                evidence=evidence,
                intent=intent,
                page_type=kind,
                fit=fit,
                serp_questions=(resolved_signals or {}).get("questions"),
                focus=focus,
            )
            result["suggestions"], result["skipped_suggestions"] = found["suggestions"], found["skipped"]
    return result
