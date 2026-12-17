"""A growth action: one page, worked for one topic, as a single piece of work.

The plan sells growth actions by the page: one, three or five pages a month. So a growth action is
not a single rule's advice but everything worth doing to one page for one topic, bundled:

- the core three: answer the question at the top (A-1), say it in the words people search (S-1),
  and add a short FAQ (S-2, or the page's FAQ markup, V-7);
- what else the page read says applies: the snippet (S-5), the opening (P-1), links from related
  pages (S-4), or a rule's own prescription.

A part is included only when the page and its data give it something to do. A core part that has
nothing to do is named as such, with the reason, and is not padded in.

The topic is a watchlist keyword. The page is chosen by the tool, with the reasons shown, and a
person can choose another.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.urls import url_variants
from app.decisions import action_context as ac
from app.decisions import serp_intent
from app.decisions import term_rules
from app.decisions import visibility_candidates as vc
from app.decisions.checklists import checklist_for
from app.decisions.faq_links import FAQ_PAGE_RE as _FAQ_PAGE
from app.decisions.faq_links import FAQ_TITLE_RE as _FAQ_TITLE
from app.decisions.faq_links import find_faq_page
from app.decisions.provisional import FOCUS_ORDER_REASONS, _opening, _tokens, order_by_focus
from app.models.client import Client
from app.models.client_focus import ClientFocus
from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageSnapshot
from app.models.engine_task import INACTIVE_STATUSES
from app.services import llm_evidence

#: A page whose title already says the topic counts for this much more than its impressions alone.
FIT_WEIGHT = 1.5
#: How many pages of a topic are listed (the highest scoring), plus the page the person came from.
PAGES_SHOWN = 50
#: Statuses that say the host would not serve our crawler, not that the page is missing or broken.
_TURNED_AWAY = frozenset({401, 403, 429, 503})
#: Parts that join the bundle when the page read produces them, in the order they are listed.
CORE = ("A-1", "S-1", "S-2", "V-7")
EXTRAS = ("MC-1", "P-1", "S-5", "S-4")
#: Parts that are never selected for the person: offered, and theirs to add. FAQ markup is not a growth lever by default.
NOT_DEFAULT = ("V-7",)
#: Parts that a link count alone used to produce. Links are suggested by the internal link tool, on relatedness.
NOT_BY_COUNT = ("V-4", "S-4")
#: Suggestions that are not offered at all here: S-6 asks which page should own the topic, and choosing the
#: page is what this screen does.
NOT_OFFERED = ("S-6",)

#: Fewer impressions than this over three months is not evidence that a page is found for a search. One action was built on 7.
MIN_IMPRESSIONS = 30
#: Where a part sits in the task. Copy is words changed in fields the page already has. Optional needs a layout change or touches
#: another page. Findings describe what happened and ask for no change, so they are data and never a checklist.
COPY, OPTIONAL, DATA = "copy", "optional", "data"
SECTION_NAMES = {COPY: "Copy updates", OPTIONAL: "Optional, if design allows", DATA: "Data"}
_SECTIONS = {
    "IM-1": COPY, "A-1": COPY, "S-1": COPY, "P-1": COPY, "S-5": COPY, "MC-1": COPY, "T-1": COPY, "PC-1": COPY, "TI-1": COPY, "CUSTOM": COPY,
    "S-2": OPTIONAL, "V-7": OPTIONAL, "FQ-1": OPTIONAL, "S-4": OPTIONAL, "V-4": OPTIONAL, "S-3": OPTIONAL, "S-6": OPTIONAL,
    "T-S1": DATA, "T-S2": DATA,
}


def section_of(part_id: str) -> str:
    """Copy, optional or data. A gap seen on the winning pages is a change to the page's structure, so it is optional; a rule's own
    prescription, and the conversion work of a leads action, is the work itself and sits with the copy."""
    if part_id in _SECTIONS:
        return _SECTIONS[part_id]
    return OPTIONAL if part_id.startswith("W-") else COPY


PART_NAMES = {
    "A-1": "Answer the question at the top",
    "S-1": "Use the phrasing people search",
    "S-2": "Add a short FAQ",
    "V-7": "Mark up the FAQ",
    "P-1": "Rewrite the opening",
    "S-5": "Reread the title and description",
    "MC-1": "Rewrite the meta for clicks",
    "S-4": "Link here from related pages",
    "FQ-1": "Link to the site's FAQ page",
    "V-4": "Add internal links",
    "IM-1": "Match the page to what the searcher wants",
    "TI-1": "Investigate crawler access",
}
#: What kind of work each part is, and what it is for. No figure is forecast for any of them.
ACTION_TYPES = {
    "A-1": "Optimize existing page", "S-1": "Optimize existing page", "S-2": "Optimize existing page", "P-1": "Optimize existing page", "S-5": "Optimize existing page",
    "MC-1": "Optimize existing page", "V-7": "Update structured data", "S-4": "Improve internal linking", "FQ-1": "Improve internal linking", "V-4": "Improve internal linking",
    "TI-1": "Investigate technical issue", "IM-1": "Optimize existing page",
}
BENEFITS = {
    "A-1": ("AI visibility", "An answer an AI platform can lift gives it something of this site to cite."),
    "S-1": ("SEO", "A title and heading in the searched words tell the search engine and the searcher the page is about this."),
    "S-2": ("SEO and AI visibility", "Questions answered on the page can be shown and cited as answers."),
    "V-7": ("SEO and AI visibility", "Markup lets a search engine read the questions and answers as such."),
    "P-1": ("SEO", "An opening that says what the page is about holds the searcher who clicked."),
    "S-5": ("SEO", "A clearer title and description can earn more of the clicks the page is already shown for."),
    "MC-1": ("SEO", "A stronger title tag and meta description earn more of the clicks the page is already shown for across page 1–2."),
    "S-4": ("SEO", "Links from related pages tell the search engine this page matters for the topic."),
    "FQ-1": ("SEO", "A link from a page on the topic helps both a reader and a search engine reach the questions answered elsewhere on the site."),
    "V-4": ("SEO", "Links from related pages tell the search engine this page matters for the topic."),
    "TI-1": ("Technical reliability", "Until our reader can fetch the page, nothing about it can be checked or measured."),
    "IM-1": ("SEO and conversion", "A page that does what the searcher came to do is the page a search engine wants to show for it."),
}
#: Parts that put an explanation into the page. They are the ones a commercial page should not take for an informational search.
#: The parts that lead an action when present: what the searcher wants, or where the work was routed.
_LEADS = ("IM-1",)
#: Parts whose worth depends on what the searcher wants. With no results page read they are held back, not guessed at.
INTENT_DEPENDENT = ("A-1", "S-1", "P-1", "S-2", "PC-1", "IM-1")
#: What the page must do for each intent on each kind of page: `(what the searcher needs from it, the changes that serve that)`.
_MATCH: dict[str, dict[str, tuple[str, list[str]]]] = {
    serp_intent.TRANSACTIONAL: {
        ac.CATEGORY: ("find, compare and buy from the range", [
            "Open with one or two sentences that say what the range is and who it is for, above the products, without pushing them down.",
            "Make the attributes buyers choose by visible on each product in the list: name, the deciding specification, size, price and availability.",
            "Add or check filters and sorting for those attributes, so a shopper can narrow the range.",
            "Link each product by its name, and link out to the closest related collections.",
        ]),
        ac.PRODUCT: ("decide on and buy this product", [
            "Say in the first lines what the product is, who it is for and what sets it apart from the others in the range.",
            "State the attributes a buyer checks before buying: specifications, size, price, availability, delivery and returns.",
            "Keep the price, options and the buy button above everything that explains.",
        ]),
        ac.SERVICE: ("book or enquire about the service", [
            "Say what the service is, who it is for, where it is offered and what happens after an enquiry.",
            "Put the way to book or enquire, and the price or how pricing works, where it can be seen without scrolling far.",
            "Show proof next to it: results, reviews, accreditations.",
        ]),
        ac.LOCATION: ("book or visit this location", [
            "Lead with the city/area served, services offered here, and immediate call or booking CTA.",
            "Show address, hours, and local customer reviews above supporting copy.",
        ]),
        ac.HOMEPAGE: ("route directly to the main offer or enquiry", [
            "State what the business offers and put the primary booking/shop CTA and top category/service links in the first screen.",
        ]),
    },
    serp_intent.COMMERCIAL: {
        ac.CATEGORY: ("compare the options before choosing", [
            "Add a short comparison of the products in the range by the attributes buyers weigh, as a table or a 'best for' line on each.",
            "Show reviews or ratings on the products in the list.",
            "Link to any buying guide the site has, and from it back to this range.",
        ]),
        ac.PRODUCT: ("judge this product against the alternatives", [
            "Say what this product is best for and how it differs from the nearest alternatives in the range.",
            "Show reviews, ratings and any independent proof on the page.",
        ]),
        ac.SERVICE: ("judge this provider against the alternatives", [
            "Say what makes this service different, with proof: results, case studies, reviews.",
            "Answer the comparison questions a buyer has: scope, price range, timescale.",
        ]),
        ac.LOCATION: ("compare this local provider against alternatives", [
            "Highlight local differentiators, service coverage, transparent scope/pricing expectations, and verified local reviews.",
        ]),
        ac.HOMEPAGE: ("understand why to choose this brand and explore key offers", [
            "Lead with clear positioning, social proof, and direct links to top service or category comparison pages.",
        ]),
        ac.ARTICLE: ("compare the options before choosing", [
            "Structure the article as the comparison it is being read for: the options, the criteria, a verdict for each kind of buyer.",
            "Link each option to its product or service page.",
        ]),
    },
    serp_intent.INFORMATIONAL: {
        ac.ARTICLE: ("understand the topic", [
            "Answer the question in the first two or three sentences, then cover what a reader asks next.",
            "Use headings that say what each section answers, so a section can be read on its own.",
        ]),
        ac.RESOURCE: ("understand the topic", [
            "Answer the question in the first two or three sentences, then cover what a reader asks next.",
            "Use headings that say what each section answers, so a section can be read on its own.",
        ]),
    },
    serp_intent.LOCAL: {
        ac.LOCATION: ("find and contact this business nearby", [
            "State the area served, the address, opening hours and phone number in text on the page.",
            "Say which services are offered at this location, with a way to book or call.",
        ]),
        ac.SERVICE: ("find this service nearby", [
            "Name the places the service is offered in the page's own text, and link to the location pages.",
            "Put the phone number and the way to book where they can be seen at once.",
        ]),
        ac.CATEGORY: ("find these products nearby or available locally", [
            "State local stock, pickup, or delivery coverage clearly and link to store/location details.",
        ]),
        ac.HOMEPAGE: ("find and contact this business nearby", [
            "State what the business does and the area it serves in the first lines, with the address, hours and phone number in text.",
        ]),
    },
    serp_intent.NAVIGATIONAL: {
        ac.HOMEPAGE: ("reach the right section of this brand quickly", [
            "Keep brand identity, primary CTA, and direct navigation links to core services/categories unmistakable above the fold.",
        ]),
        ac.SERVICE: ("confirm this is the official service page and take the next step", [
            "Confirm the exact service name in the title and H1 and place the primary CTA above the fold.",
        ]),
        ac.LOCATION: ("get this location's contact details, hours, or directions", [
            "Keep address, phone, hours, and booking link immediately visible at the top.",
        ]),
        ac.CATEGORY: ("reach the specific collection and browse items immediately", [
            "Keep the collection heading concise above the product grid with working filters.",
        ]),
    },
}
#: What each consumer need asks of the page's message and proof.
_NEED_LINE = {
    "help": "lead with how it solves the practical problem, in plain steps",
    "reassure": "lead with what makes it safe, simple and trustworthy, and show the proof beside the claim",
    "educate": "explain the differences that matter so the reader can decide for themselves",
    "surprise": "show what is new or unexpected about it",
    "impress": "show quality, recognition and who else chooses it",
    "thrill": "show the experience and energy of it",
}


def _key(keyword: str) -> str:
    return " ".join(keyword.lower().split())


def resolve_topic(db: Session, client: Client, month: str, search: str, page: str) -> dict[str, Any]:
    """The topic a candidate belongs to.

    A search takes the watchlist keyword it contains (the longest), else it is its own topic. A page picked
    from the Traffic or Leads list has no search, so its topic is the search that brings it the most
    impressions (brand searches excluded), narrowed to a watchlist keyword the same way.
    """
    from sqlalchemy import func

    from app.models.gsc import FactGscQueryPage
    from app.models.watchlist import WatchlistKeyword

    keywords = sorted({_key(k.keyword) for k in db.query(WatchlistKeyword).filter(WatchlistKeyword.client_id == client.id)}, key=len, reverse=True)

    def narrow(text: str) -> tuple[str, str]:
        for kw in keywords:
            if f" {kw} " in f" {text} ":
                return kw, "the watchlist keyword it contains"
        return text, "the search itself"

    text = _key(search)
    if text and not text.startswith("("):
        keyword, source = narrow(text)
        return {"keyword": keyword, "source": source}

    year, mon = int(month[:4]), int(month[5:7])
    start, end = vc.windows(date(year, mon, 1))["current"]
    q = func.lower(func.trim(FactGscQueryPage.query))
    rows = (
        db.query(q, func.sum(FactGscQueryPage.impressions))
        .filter(FactGscQueryPage.client_id == client.id, FactGscQueryPage.normalized_url == page, FactGscQueryPage.date >= start, FactGscQueryPage.date <= end)
        .group_by(q)
        .order_by(func.sum(FactGscQueryPage.impressions).desc())
        .all()
    )
    brand = vc.brand_keys(client)
    for query_text, _ in rows:
        if not vc.is_brand(query_text, brand):
            keyword, source = narrow(query_text)
            return {"keyword": keyword, "source": f"the page's top search" + (f", narrowed to {source}" if source != "the search itself" else "")}
    return {"keyword": None, "source": "no search in Search Console brings this page impressions"}


def _window(month: str) -> tuple[date, date]:
    return vc.windows(date(int(month[:4]), int(month[5:7]), 1))["current"]


def site_pages(db: Session, client: Client) -> dict[str, str] | None:
    """Address and title of every page in the newest site crawl, or None when the site has not been crawled."""
    from sqlalchemy import func

    newest = db.query(func.max(FactCrawlPageSnapshot.snapshot_date)).filter(FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY).scalar()
    if newest is None:
        return None
    rows = db.query(FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.title).filter(
        FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageSnapshot.snapshot_date == newest)
    return {url: title or "" for url, title in rows}


def _reading(signals: dict[str, Any] | None) -> dict[str, Any]:
    """The search's intent as read from its results page, or "not read" when none was passed in."""
    return (signals or {}).get("reading") or serp_intent.not_read()


def topic_pages(db: Session, client: Client, month: str, keyword: str, include: str | None = None, signals: dict[str, Any] | None = None, exact: bool = False) -> dict[str, Any]:
    """The pages that show for searches containing `keyword`, with the one the tool would work on first.

    With `exact`, only the pages that show for that one search, word for word. A growth action is about one term
    on one page; the wider list (every search containing a watchlist keyword) is for browsing a topic and must not
    stand in for the term.

    Brand searches are left out: no page work moves them. A page scores its impressions, times 1.5
    when its title already says the topic. The reasons are returned so a person can overrule it.

    A page the crawl was turned away from (no status, or a 401, 403, 429 or 503, and no title kept)
    has no title to judge. It is counted as if its title fits and marked `title_read: False`: a
    page the host would not show us must not lose the choice for a title nobody saw.
    """
    kw = _key(keyword)
    year, mon = int(month[:4]), int(month[5:7])
    start, end = vc.windows(date(year, mon, 1))["current"]
    rows = vc._aggregate(db, client.id, start, end, [kw])
    if exact:
        rows = {key: n for key, n in rows.items() if key[0] == kw}
    brand = () if exact else vc.brand_keys(client)

    pages: dict[str, dict[str, Any]] = defaultdict(lambda: {"impressions": 0.0, "clicks": 0.0, "weighted": 0.0, "searches": 0, "top": ("", 0.0)})
    for (text, url), n in rows.items():
        if vc.is_brand(text, brand):
            continue
        p = pages[url]
        p["impressions"] += n["impressions"]
        p["clicks"] += n["clicks"]
        p["weighted"] += n["position"] * n["impressions"]
        p["searches"] += 1
        if n["impressions"] > p["top"][1]:
            p["top"] = (text, n["impressions"])

    titles: dict[str, str] = {}
    turned_away: set[str] = set()
    for url, title, status in (
        db.query(FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.title, FactCrawlPageSnapshot.status_code).filter(
            FactCrawlPageSnapshot.client_id == client.id,
            FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY,
            FactCrawlPageSnapshot.normalized_url.in_(list(pages)),
        )
        .order_by(FactCrawlPageSnapshot.snapshot_date)
    ):
        titles[url] = title
        turned_away.discard(url)
        if not title and (status is None or status in _TURNED_AWAY):
            turned_away.add(url)
    wanted = _tokens(kw)
    kinds = {url: ac.classify_page(url, title=titles.get(url) or "") for url in pages}
    intent = _reading(signals)
    out = []
    for url, p in pages.items():
        title = titles.get(url) or ""
        kind = kinds[url]
        fit = ac.compatibility(intent, kind)
        title_read = url not in turned_away
        fits_title = bool(wanted) and wanted <= _tokens(title)
        impressions = p["impressions"]
        out.append(
            {
                "url": url,
                "impressions": round(impressions),
                "clicks": round(p["clicks"]),
                "position": round(p["weighted"] / impressions, 1) if impressions else None,
                "searches": p["searches"],
                "top_search": p["top"][0],
                "title": title,
                "title_says_topic": fits_title,
                "title_read": title_read,
                "score": round(impressions * (FIT_WEIGHT if fits_title or not title_read else 1.0), 1),
                "page_type": kind["type"], "page_type_name": kind["name"], "fit": fit["level"], "fit_why": fit["why"],
            }
        )
    # Suitability first, then the score: a page that does not suit the search does not win on impressions.
    out.sort(key=lambda r: (r["fit"] == ac.LOW, -r["score"]))
    shown = out[:PAGES_SHOWN]
    # The page being planned from is always on the list, however few impressions it has: it is the one a person came to choose.
    if include and all(r["url"] != include for r in shown):
        shown += [r for r in out if r["url"] == include]
    return {
        "keyword": kw,
        "window": {"from": start.isoformat(), "to": end.isoformat()},
        "recommended": out[0]["url"] if out else None,
        "pages": shown,
        "total_pages": len(out),
        "intent": intent,
        "unsuitable": sum(1 for r in out if r["fit"] == ac.LOW),
        "rule": f"Impressions for searches containing “{kw}” over three months, counted {FIT_WEIGHT:g}× when the page's title already says the topic, or when the site turned our crawler away from the page so its title is not known. Brand searches are left out. A page whose type does not suit the search's intent is listed after the ones that do, whatever its impressions.",
    }


def _plain(line: str) -> str:
    """Evidence lines come from the shared rules and can name a table; a person reading the task should not meet that."""
    return line.replace("facts_crawl_internal_links:", "From the site crawl:")


def _part(id_: str, source: dict[str, Any], *, core: bool) -> dict[str, Any]:
    return {
        "id": id_,
        "name": PART_NAMES.get(id_) or (source.get("title") or id_),
        "title": source.get("title") or PART_NAMES.get(id_) or id_,
        "why": source.get("why") or "",
        "steps": list(source.get("steps") or []),
        "evidence": [_plain(e) for e in source.get("evidence") or []],
        "core": core,
        "confirmed_by_rule": source.get("action_id") is not None,
        "action_type": source.get("action_type") or ACTION_TYPES.get(id_) or ("Improve conversion path" if id_.startswith("F-") else "Optimize existing page"),
        "benefit": source.get("benefit") or BENEFITS.get(id_, ("SEO", ""))[0],
        "benefit_why": source.get("benefit_why") or BENEFITS.get(id_, ("", ""))[1],
    }


def _evidence(read: dict[str, Any], intent: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    """Where the page's facts came from, how far they can be trusted, and what is assumed and not checked."""
    outcome = read.get("outcome") or "read"
    source = read.get("evidence_source") or "live"
    unverified: list[str] = []
    if source == "crawl":
        day = read.get("crawl_date") or "an earlier date"
        unverified.append(f"The page was not read live ({ac.OUTCOME_NAMES[outcome].lower()}). Its facts are from the site crawl of {day}, which holds the title, description, headings, the first paragraph under each heading and markup. What is live now may differ.")
    if not ac.is_read(intent):
        unverified.append(f"{intent['name']}. {intent.get('uncertainty') or ''} Recommendations that depend on intent are held back.".replace("  ", " "))
    elif intent.get("uncertainty"):
        unverified.append(f"About the results page: {intent['uncertainty']}")
    if template["shared"] is None:
        unverified.append(template["note"])
    confidence = "low" if source == "none" else "medium" if source == "crawl" or intent["confidence"] in ("low", "none") else "high"
    if source != "none" and not ac.is_read(intent):
        confidence = "medium"
    return {
        "crawl_status": outcome, "crawl_status_name": ac.OUTCOME_NAMES[outcome], "source": source, "crawl_date": read.get("crawl_date"),
        "confidence": confidence, "sufficient": source in ("live", "crawl"), "unverified": unverified,
        "summary": {"live": "The page was read live.", "crawl": f"The page was not read live; the site crawl of {read.get('crawl_date')} is used.", "none": "The page could not be read and no earlier copy is held."}[source],
    }


def _investigation(chosen: dict[str, Any], topic: dict[str, Any], read: dict[str, Any], received: str | None) -> dict[str, Any]:
    """The part offered when our reader was stopped and nothing is held to judge the page by.

    Nothing about the page's content is stated: it was not seen. The refusal is the finding, and what it
    means for search engines is said only as far as the evidence goes.
    """
    outcome = read.get("outcome") or "other"
    finding = ac.technical_finding(outcome, impressions=int(chosen["impressions"]), window_to=topic["window"]["to"])
    seen = read.get("blocked") or read.get("error") or "the page did not load"
    return {
        "id": "TI-1", "name": PART_NAMES["TI-1"], "core": True, "confirmed_by_rule": False,
        "title": f"Investigate why our reader cannot fetch this page ({ac.OUTCOME_NAMES[outcome].lower()})",
        "why": f"{finding['classification']}. {finding['impact']}",
        "steps": [
            "Open the page in a browser, signed out, and confirm it loads for a visitor.",
            "In Search Console, run URL Inspection on the page and record whether Google can fetch and index it.",
            "Read robots.txt for rules that name crawlers, and the host's firewall, CDN or bot-protection settings for rules that block unknown crawlers.",
            "If the block is a bot rule, ask the host to allow OrganicIQBot, then read the page again here.",
            "Do not change the page's content on the strength of this action: it has not been read.",
        ],
        "evidence": [f"What our reader got: {seen}", *([received] if received else []), finding["google"]],
        "action_type": ACTION_TYPES["TI-1"], "benefit": BENEFITS["TI-1"][0], "benefit_why": BENEFITS["TI-1"][1],
        "classification": finding["classification"],
    }


def _existing_page(topic: dict[str, Any], site: dict[str, str] | None, keyword: str, chosen_url: str, kinds: frozenset[str]) -> dict[str, Any] | None:
    """A page of this site, of one of `kinds`, that already covers the topic: one that shows for it, or one whose title says it."""
    showing = [p for p in topic["pages"] if p["url"] != chosen_url and p["page_type"] in kinds]
    if showing:
        best = max(showing, key=lambda p: p["impressions"])
        return {"url": best["url"], "title": best["title"], "how": f"it already shows for this topic ({best['impressions']:,} impressions)"}
    wanted = _tokens(keyword)
    for url, title in (site or {}).items():
        if url != chosen_url and wanted and wanted <= _tokens(title) and ac.classify_page(url, title=title)["type"] in kinds:
            return {"url": url, "title": title, "how": "its title says the topic"}
    return None


def _suggested_page(topic: dict[str, Any], site: dict[str, str] | None, chosen: dict[str, Any], kind: dict[str, Any], fit: dict[str, Any], wants: str | None) -> dict[str, Any]:
    """The page of the right kind for a search this page does not suit. Named for the person to review on its own.

    Never switched to and never worked on inside this action. Where the site has no such page, that is said, and
    whether to make one is left as a separate decision: the format that ranks informs it and does not dictate it.
    """
    kinds = ac.INFORMATIONAL_PAGES if wants == "article" else ac.COMMERCIAL_PAGES if wants == "selling page" else None
    found = _existing_page(topic, site, topic["keyword"], chosen["url"], kinds) if kinds else None
    if found is None:
        better = _better_page(topic, chosen, fit)
        found = {"url": better["url"], "title": next((p["title"] for p in topic["pages"] if p["url"] == better["url"]), ""), "how": f"it shows for this search and suits it better ({better['impressions']:,} impressions)"} if better else None
    what = {"article": "an article or guide", "selling page": "a product, collection or service page"}.get(wants or "", "a different kind of page")
    if found:
        return {
            "kind": wants, "exists": True, "url": found["url"], "title": found["title"],
            "why": f"This search is better served by {what}, and one already exists: {found['how']}.",
            "next": "Review that page on its own. This action is not moved to it.",
        }
    checked = "none shows for it in Search Console and none in the site crawl says the topic in its title" if site is not None else "none shows for it in Search Console, and the site has not been crawled, so check before deciding"
    return {
        "kind": wants, "exists": False, "url": None, "title": None,
        "why": f"This search is better served by {what}. This site has none for it: {checked}.",
        "next": "Whether to create one is a separate decision. Nothing is planned for it here.",
    }


def _intent_match(search: str, intent: dict[str, Any], kind: dict[str, Any]) -> dict[str, Any] | None:
    """The part that says what the searcher wants and what this kind of page must do about it.

    Built only from a results page that was read. Its evidence is what was seen on that page; the consumer need, when
    one was found, shapes the message and is marked as observed or inferred.
    """
    if not ac.is_read(intent):
        return None
    # The primary intent only. Borrowing the secondary one's advice told a blog post to "help them understand the topic"
    # for a search read as transactional. A mixed search has two leading intents, so either may be matched.
    found = None
    for i in ((intent["primary"], intent.get("secondary")) if intent["intent"] == serp_intent.MIXED else (intent["primary"],)):
        found = _MATCH.get(i or "", {}).get(kind["type"])
        if found:
            break
    if not found:
        return None
    wants, steps = found
    steps = list(steps)
    styles = intent.get("content_styles") or {}
    types = intent.get("content_types") or {}
    # What ranks, and the need read from it, describe the results page. As checklist lines they read as instructions ("directory-style
    # lists of contractors" on a consulting page), so they are kept with the evidence.
    need = intent.get("consumer_need")
    evidence = list(intent["evidence"])
    if intent.get("content_to_match"):
        evidence.append(f"What ranks for this search: {intent['content_to_match']}")
    if need:
        evidence.append(f"Message ({need['name']}, {need['basis']}): {_NEED_LINE[need['need']]}.")
    if types:
        evidence.append("Ranking content types: " + ", ".join(f"{n} {t}" for t, n in types.items()) + ".")
    if styles:
        evidence.append("Ranking content styles: " + ", ".join(f"{n} {t}" for t, n in styles.items()) + ".")
    if need:
        evidence.append(f"Consumer need ({need['basis']}): {need['evidence']}")
    return {
        "id": "IM-1", "name": PART_NAMES["IM-1"], "core": True, "confirmed_by_rule": False,
        "title": f"Help the searcher {wants}",
        "why": f"{intent.get('searcher_goal') or ''} The results page for “{search}” was read as {intent['name'].lower()}, and a {kind['name'].lower()} serves that by helping them {wants}.".strip(),
        "steps": steps, "evidence": evidence,
        "action_type": ACTION_TYPES["IM-1"], "benefit": BENEFITS["IM-1"][0], "benefit_why": BENEFITS["IM-1"][1],
    }


_SERVES = {"search": "SEO", "llm": "AI visibility", "both": "SEO and AI visibility"}


def _gap_part(n: int, gap: dict[str, Any], intent_read: bool) -> dict[str, Any]:
    """One thing the winners do that this page does not, as a part: the issue, the evidence, the change, what to expect and how to check."""
    name = gap["change"].split(". ")[0].rstrip(".")
    return {
        "id": f"W-{n}", "name": name if len(name) <= 90 else name[:87].rstrip() + "…", "core": True, "confirmed_by_rule": False,
        "title": gap["change"], "why": gap["issue"],
        "steps": [gap["change"], *([f"Expected: {gap['expected_outcome']}"] if gap["expected_outcome"] else []), *([f"Check afterwards: {gap['validation']}"] if gap["validation"] else [])],
        "evidence": [f"{'Observed' if gap['basis'] == 'observed' else 'Inferred'} from the winning pages: {gap['evidence']}", "Seen on: " + ", ".join(gap["seen_on"])],
        "action_type": "Optimize existing page", "benefit": _SERVES[gap["serves"]],
        "benefit_why": gap["expected_outcome"], "basis": gap["basis"], "serves": gap["serves"],
    }


_FIT_RANK = {ac.HIGH: 0, ac.MEDIUM: 1, ac.UNVERIFIED: 2, ac.LOW: 3}


def _better_page(topic: dict[str, Any], chosen: dict[str, Any], fit: dict[str, Any]) -> dict[str, Any] | None:
    """Another page of this site that shows for the same term and suits it better. Named for the person to consider; never switched to."""
    mine = _FIT_RANK[fit["level"]]
    better = [p for p in topic["pages"] if p["url"] != chosen["url"] and _FIT_RANK.get(p["fit"], 2) < mine and _FIT_RANK.get(p["fit"], 2) <= 1]
    if not better:
        return None
    best = min(better, key=lambda p: (_FIT_RANK[p["fit"]], -p["impressions"]))
    return {"url": best["url"], "fit": best["fit"], "impressions": best["impressions"], "why": best["fit_why"]}


def active_focus(db: Session, client: Client, month: str | None = None) -> str:
    """Resolve the active `ClientFocus` (`visibility`, `traffic`, `leads`) for `month` or current/latest month."""
    if month:
        try:
            first = date(int(month[:4]), int(month[5:7]), 1)
            row = (
                db.query(ClientFocus.focus)
                .filter(ClientFocus.client_id == client.id, ClientFocus.month == first)
                .one_or_none()
            )
            if row and row[0] in FOCUS_ORDER_REASONS:
                return row[0]
        except (ValueError, TypeError):
            pass
    today_first = date.today().replace(day=1)
    row = (
        db.query(ClientFocus.focus)
        .filter(ClientFocus.client_id == client.id, ClientFocus.month == today_first)
        .one_or_none()
    )
    if row and row[0] in FOCUS_ORDER_REASONS:
        return row[0]
    latest = (
        db.query(ClientFocus.focus)
        .filter(ClientFocus.client_id == client.id)
        .order_by(ClientFocus.month.desc())
        .first()
    )
    if latest and latest[0] in FOCUS_ORDER_REASONS:
        return latest[0]
    return "visibility"


def _duplicate(db: Session, client: Client, planned_month: str | None, keyword: str | list[str], page: str) -> str | None:
    """The title of an active growth action already planned for this page and term. A task made before the term itself was stored
    carries the watchlist keyword, so both are looked for."""
    if not planned_month:
        return None
    from app.models.engine_task import EngineTask

    names = sorted({_key(k) for k in ([keyword] if isinstance(keyword, str) else keyword) if k})

    row = db.query(EngineTask.title).filter(
        EngineTask.client_id == client.id, EngineTask.month == planned_month, EngineTask.kind == "growth_action",
        EngineTask.search.in_(names), EngineTask.page_url == page, ~EngineTask.status.in_(INACTIVE_STATUSES),
    ).first()
    return row[0] if row else None


def _prior_rejections(db: Session, client: Client, page: str) -> list[dict[str, Any]]:
    from app.models.engine_task import EngineTask

    urls = url_variants(page) or [page]
    lower_urls = list({u.lower() for u in urls})
    rows = (
        db.query(EngineTask)
        .filter(
            EngineTask.client_id == client.id,
            or_(EngineTask.page_url.in_(urls), func.lower(EngineTask.page_url).in_(lower_urls)),
            EngineTask.status == "rejected",
        )
        .order_by(EngineTask.rejected_at.desc().nullslast(), EngineTask.confirmed_at.desc())
        .limit(10)
        .all()
    )
    return [
        {
            "id": str(t.id),
            "month": t.month,
            "search": t.search,
            "rule_id": t.rule_id,
            "title": t.title,
            "rejection_reason": t.rejection_reason,
            "rejection_reason_label": ac.REJECTION_REASONS.get(t.rejection_reason) if t.rejection_reason else None,
            "rejection_note": t.rejection_note,
            "rejected_by": t.rejected_by,
            "rejected_at": t.rejected_at.isoformat() if t.rejected_at else None,
        }
        for t in rows
    ]


def build(
    db: Session,
    client: Client,
    month: str,
    keyword: str,
    *,
    page: str | None,
    diagnose,
    evidence_for,
    extra_suggestions: list[dict[str, Any]] | None = None,
    signals_for=None,
    planned_month: str | None = None,
    search: str | None = None,
    winners_for=None,
    focus: str | None = None,
    note: str | None = None,
    exclude_terms: list[str] | None = None,
    target: bool = False,
    prompt: str | None = None,
) -> dict[str, Any]:
    """Diagnose one page for one term and bundle what applies into one growth action.

    `note` is the strategist's direction for the action ("Target the Southeast, do not restrict to Florida"). It heads the task.
    `exclude_terms` are words and phrases never to put forward, added to the client's own list. With `target`, `search` is a term
    the strategist is aiming the page at: it is used even when the page does not show for it yet, and the action says so.
    `prompt` is the question to work the page toward for this action, in place of the watchlist keyword's paired prompt. The AI
    platforms were not asked it, so what they cited is still what was measured for the paired prompt.

    `search` is the term the person selected and `page` the page they selected. Both are used exactly as given:
    the results page read is that term's, the page worked on is that page. `keyword` is the watchlist keyword the
    term is grouped under, kept as a label. The engine used to swap the term for the watchlist keyword to pick a
    "best page", then swap it again for that page's top search to read intent, so the advice was for a search
    nobody chose on a page nobody chose. If another page would serve the term better it is named in
    `better_page`; it is never switched to.

    Without `search` (a page picked from the Traffic or Leads list has none) the page's top search for the
    watchlist keyword is used, and `search_source` says so.

    `diagnose(search, url, row, evidence)` and `evidence_for(search, url)` are the page reader and the
    evidence builder, passed in so this module stays free of HTTP and of the router. `signals_for(search)`
    returns what is held about the search beyond its words: `{vendor_intents, serp_item_types, serp_date}`.

    Before anything is bundled the search's intent and the page's type are established, and the two are
    compared. A commercial page that shows for a search asking for an explanation is not rewritten to
    explain: the work is routed to a supporting article. A page our reader could not fetch, with no earlier
    copy held, gets an investigation and nothing else. The bundle then has to pass `action_context.validate`.
    """
    term = _key(search) if search and not _key(search).startswith("(") else None
    note = " ".join((note or "").split()) or None
    excluded = term_rules.clean_excluded([*(getattr(client, "excluded_terms", None) or []), *(exclude_terms or [])])
    no_data = False
    if term:
        signals = signals_for(term) if signals_for else None
        topic = topic_pages(db, client, month, term, include=page, signals=signals, exact=True)
        chosen = (next((p for p in topic["pages"] if p["url"] == page), None) if page else topic["pages"][0]) if topic["pages"] else None
        if chosen is None and target and page:
            # A term the strategist is aiming at. The page does not show for it yet, which is the point of the work.
            no_data = True
            titles = site_pages(db, client) or {}
            kind_ = ac.classify_page(page, title=titles.get(page) or "")
            fit_ = ac.compatibility(_reading(signals), kind_)
            chosen = {
                "url": page, "impressions": 0, "clicks": 0, "position": None, "searches": 0, "top_search": term, "title": titles.get(page) or "",
                "title_says_topic": False, "title_read": True, "score": 0.0, "page_type": kind_["type"], "page_type_name": kind_["name"],
                "fit": fit_["level"], "fit_why": fit_["why"],
            }
            topic["pages"] = [*topic["pages"], chosen]
        if not topic["pages"]:
            return {"ok": False, "error": f"No page shows for “{term}” in Search Console over the last three months. To aim a page at it anyway, set it as a target term."}
        if chosen is None:
            return {"ok": False, "error": f"That page does not show for “{term}” in Search Console over the last three months. To aim it at this term anyway, set it as a target term."}
        search, search_source = term, ("a target term you set; the page does not show for it yet" if no_data else "a target term you set" if target else "the search you selected")
    else:
        topic = topic_pages(db, client, month, keyword, include=page, signals=None)
        if not topic["pages"]:
            return {"ok": False, "error": f"No page shows for a search containing “{topic['keyword']}” in Search Console over the last three months."}
        chosen = next((p for p in topic["pages"] if p["url"] == page), None) if page else topic["pages"][0]
        if chosen is None:
            return {"ok": False, "error": "That page does not show for this topic."}
        search, search_source = chosen["top_search"], "this page's top search for the watchlist keyword (no search was selected)"
        signals = signals_for(search) if signals_for else None
    topic["label"] = _key(keyword)
    row = vc.lookup_pair(db, client, month, search, chosen["url"])
    if row is None and no_data:
        row = {"search": search, "page": chosen["url"], "impressions": 0, "clicks": 0, "position": 100.0, "band": None, "expected_extra_clicks": 0.0}
    if row is None:
        return {"ok": False, "error": "The page's numbers for this search could not be worked out."}

    site = site_pages(db, client)
    intent = _reading(signals)
    # The reading must be of the term on the screen. One that is not is worth nothing here, and is not used.
    if intent.get("search") and _key(intent["search"]) != _key(search):
        intent = serp_intent.not_read(f"The results page returned was for “{intent['search']}”, not “{search}”, so it was not used.")
    page_evidence = evidence_for(search, chosen["url"])
    if isinstance(page_evidence, dict):
        page_evidence["excluded_terms"] = excluded
    result = diagnose(search, chosen["url"], row, page_evidence)
    read = result["read"]
    facts = result.get("page_facts") or {}
    stopped = not read.get("ok") or bool(read.get("blocked"))
    if stopped:
        read = {**read, "evidence_source": "none", "outcome": read.get("outcome") or "other"}
    resolved_focus = focus if focus in FOCUS_ORDER_REASONS else active_focus(db, client, planned_month or month)
    style_notes = (getattr(client, "style_notes", None) or "").strip() or None
    site_notes = (getattr(client, "site_notes", None) or "").strip() or None
    #: The question the action works toward and where it came from. Filled once the page is read; an action stopped earlier has none.
    asking: dict[str, str | None] = {"prompt": None, "source": None}
    #: Things worth doing that are not work on this page: an article a comparison search needs, a change to pitch to the client.
    ideas: list[dict[str, Any]] = list(result.get("ideas") or [])
    kind = ac.classify_page(chosen["url"], schema_types=facts.get("schema_types"), title=facts.get("title") or chosen["title"], h1=facts.get("h1"))
    fit = ac.compatibility(intent, kind)
    template = ac.template_of(chosen["url"], kind["type"], list(site) if site is not None else None)
    evidence = _evidence(read, intent, template)
    duplicate = _duplicate(db, client, planned_month, [topic["keyword"], topic["label"], search], chosen["url"])
    prior_rejections = _prior_rejections(db, client, chosen["url"])
    checklist = checklist_for(kind["type"], facts, focus=resolved_focus) if not stopped else []

    def finish(parts: list[dict[str, Any]], left_out: list[dict[str, str]], optional: list[dict[str, Any]], *, mismatch: bool, observations: list[dict[str, Any]], suggested: dict[str, Any] | None = None, held: list[dict[str, Any]] | None = None, nothing: str | None = None) -> dict[str, Any]:
        held = held or []
        parts = order_by_focus(parts, resolved_focus)
        # Copy first, then what needs design, then findings. Within each the focus order stands (the sort is stable).
        parts.sort(key=lambda p: (COPY, OPTIONAL, DATA).index(section_of(p["id"])))
        for p in parts + optional + held:
            p.update(ac.scope_of(p["id"], template))
            p["section"] = section_of(p["id"])
        for p in held:
            p["role"] = "held"
        # One primary action; the rest support it. What is offered but not selected stays optional.
        for n, p in enumerate(parts):
            p["role"] = "primary" if n == 0 else "supporting"
        for p in optional:
            p["role"] = "optional"
        gate = ac.validate(intent=intent, page=kind, fit=fit, evidence=evidence, template=template, parts=parts, mismatch=mismatch, duplicate_of=duplicate)
        context = {
            "intent": intent, "page_type": kind, "fit": fit, "template": template, "evidence": evidence, "validation": gate, "mismatch": mismatch,
            "action_types": list(dict.fromkeys(p["action_type"] for p in parts)),
            "benefits": list(dict.fromkeys(p["benefit"] for p in parts)),
            "checklist": checklist,
            "style_notes": style_notes,
            "site_notes": site_notes,
            "focus": resolved_focus,
            "note": note,
            "excluded_terms": excluded,
            "target": bool(target),
        }
        context["winners"] = winners
        base = {
            "topic": topic, "keyword": topic["label"], "page": chosen["url"], "chosen": chosen, "search": search, "search_source": search_source,
            "row": row, "context": context, "checklist": checklist, "focus": resolved_focus, "focus_order_reason": FOCUS_ORDER_REASONS[resolved_focus],
            "prior_rejections": prior_rejections,
            "better_page": None if mismatch else _better_page(topic, chosen, fit), "suggested_page": suggested,
            "note": note, "excluded_terms": excluded, "target": bool(target), "ideas": ideas,
            "prompt": asking["prompt"], "prompt_source": asking["source"],
        }
        done = {"left_out": left_out, "optional": optional, "observations": observations, "opening": _opening_text(result), "held": held}
        if duplicate:
            return {**base, "ok": False, "error": gate["summary"], "left_out": left_out}
        if not parts:
            # A finding does not have to produce work. Nothing recommended is an answer, with its reason, and not an error.
            reason = nothing or (
                f"{fit['why']} No change to this page is recommended for this search." if mismatch
                else "Nothing was found on this page to change for this search."
            )
            return {**base, "ok": True, "parts": [], **done, "nothing_recommended": {"reason": reason}}
        if gate["verdict"] == ac.REJECT:
            return {**base, "ok": False, "error": gate["summary"], "left_out": left_out}
        return {**base, "ok": True, "parts": parts, **done, "nothing_recommended": None}

    winners: dict[str, Any] | None = None
    if stopped:
        received = ((read.get("received") or {}).get("status"))
        return finish([_investigation(chosen, topic, read, f"HTTP {received} was returned." if received else None)], [], [], mismatch=False, observations=result.get("observations") or [])

    # A term nobody may use is not worked on, whoever picked it.
    banned = term_rules.excluded_by(search, excluded)
    if banned:
        return finish([], [], [], mismatch=False, observations=result["observations"], nothing=f"“{search}” contains “{banned}”, which is excluded for this client. Choose another term for this page.")
    # A comparison search on a page that sells one thing: an article answers it, this page does not.
    if term_rules.is_listicle(search) and kind["type"] in (ac.PRODUCT, ac.SERVICE, ac.LOCATION, ac.LANDING):
        ideas.insert(0, {"kind": "content", "term": search, "impressions": int(chosen["impressions"]), "position": chosen["position"],
                         "why": f"“{search}” is a comparison search. It needs a round-up or guide that links to this page, not a change to a {kind['name'].lower()}."})
        return finish([], [], [], mismatch=False, observations=result["observations"], nothing=f"“{search}” is a comparison search, and this is a {kind['name'].lower()}. It is listed as a content idea. Choose the term this page should be found for.")
    # Too few impressions to say the page is found for this search at all. A target term is exempt: it is chosen, not observed.
    if not target and not extra_suggestions and int(chosen["impressions"]) < MIN_IMPRESSIONS:
        return finish([], [], [], mismatch=False, observations=result["observations"], nothing=(
            f"This page had {int(chosen['impressions'])} impressions for “{search}” over three months, too few to show it is found for that search. "
            "No change is recommended on that evidence. If this is the term the page should win, set it as a target term."))

    found: dict[str, dict[str, Any]] = {}
    for s in result["suggestions"]:
        found[s["id"]] = s
    for p in result["prescriptions"]:
        found[p["action_id"]] = {**p, "steps": p.get("steps") or []}

    parts: list[dict[str, Any]] = []
    left_out: list[dict[str, str]] = []
    skipped = {s["id"]: s["reason"] for s in result["skipped_suggestions"]}
    paired = llm_evidence.paired_keyword(db, client, search)
    paired_prompt = " ".join(paired.paired_ai_prompt.split()) if paired is not None else ""
    own_prompt = " ".join((prompt or "").split())
    prompt = own_prompt or paired_prompt
    asking.update(prompt=prompt or None, source="set for this action" if own_prompt else "paired with the watchlist keyword" if prompt else None)

    read_intent = ac.is_read(intent)
    # This page is not the kind that ranks for the search. No work for the search is placed on it, and none is moved to
    # another page inside this action: the page of the right kind is named separately, for the person to review on its own.
    # What stays is only what stands on the page's own evidence, whatever the search (the conversion parts of a page
    # picked from the Traffic or Leads list).
    mismatch = read_intent and fit["level"] == ac.LOW
    if mismatch:
        explains = kind["type"] in ac.INFORMATIONAL_PAGES
        wants = "article" if not explains and (fit.get("leads") == ac.EXPLAINING or (fit.get("leads") is None and intent["primary"] == ac.INFORMATIONAL)) else \
            "selling page" if explains and (fit.get("leads") == ac.SELLING or (fit.get("leads") is None and intent["primary"] in (ac.TRANSACTIONAL, ac.LOCAL))) else None
        own = [_part(extra["id"], extra, core=False) for extra in extra_suggestions or []]
        considered = [
            {"id": id_, "name": PART_NAMES.get(id_) or found[id_].get("title") or id_, "reason": f"Not recommended here: {fit['why']} Work for this search belongs on the kind of page that ranks for it."}
            for id_ in found
        ]
        return finish(own, considered, [], mismatch=True, observations=result["observations"], suggested=_suggested_page(topic, site, chosen, kind, fit, wants))

    # A product or collection page opens with what is for sale. A question answered at its top displaces that, whatever the
    # search and whatever the question, so it is never added there automatically.
    no_top_answer = kind["type"] in (ac.PRODUCT, ac.CATEGORY)
    # Words in the search that the page never uses. On a commercial page that can be demand for something the product is not.
    missing = [t for t in facts.get("search_terms_missing") or []]
    claim_risk = bool(missing) and kind["type"] in ac.COMMERCIAL_PAGES
    barred: dict[str, str] = {}
    if not read_intent:
        # No results page, no intent, and so nothing that depends on what the searcher wants. What stands on other evidence carries on.
        for id_ in INTENT_DEPENDENT:
            barred[id_] = f"Held: {intent['name']}. This part depends on what the searcher wants, which has not been read."
    elif intent["primary"] in (serp_intent.TRANSACTIONAL, serp_intent.LOCAL, serp_intent.NAVIGATIONAL) and kind["type"] not in ac.INFORMATIONAL_PAGES:
        # Someone here to buy, book or reach a site is not helped by an answer or a rewritten opening built for a reader.
        target_label = "page whose type is not established" if kind["type"] == ac.OTHER else kind["name"].lower()
        for id_ in ("A-1", "P-1"):
            barred[id_] = f"Not added: the search is {intent['name'].lower()}, so an explanation at the top of a {target_label} does not serve it."
    if kind["type"] in (ac.COMMERCIAL_PAGES | {ac.HOMEPAGE, ac.ABOUT}) and "A-1" not in barred:
        # "Answer in the first two or three sentences" is how an article or a glossary entry opens. A service page leads with the service.
        # A page whose type could not be told is left to the intent rules below.
        barred["A-1"] = f"Not added: answering a question in the first sentences is for an article, guide or glossary entry, and this is a {kind['name'].lower()}."
    if read_intent and no_top_answer and "A-1" not in barred:
        barred["A-1"] = f"Not added: a {kind['name'].lower()} opens with what is for sale, and a question answered at the top displaces that. A brief clarification in the page's description is offered below instead."
    if claim_risk and "S-1" not in barred:
        words = ", ".join(f"“{w}”" for w in missing[:4])
        barred["S-1"] = f"Not added: the search uses words this page never does ({words}). On a {kind['name'].lower()} that can mean people want something this is not, so the wording is not copied in. Use it only if it is true of what is sold."
        evidence["unverified"].append(f"Whether the page's product or service really is what the search names ({words}) has not been checked.")
    # A link count is not a reason to add links, and FAQ markup is not a growth lever by default. Neither makes a task of its own.
    for id_ in NOT_BY_COUNT:
        barred[id_] = "Not added: how many links a page has is not a reason to add more. Link suggestions come from the internal link tool, which checks that the two pages are related."

    # Order: the core parts, then every rule that fired (a prescription is a fact, not a hunch), then the extras.
    for id_ in CORE:
        if id_ in found and id_ not in barred and id_ not in NOT_DEFAULT:
            parts.append(_part(id_, found[id_], core=True))
    fired = [p["action_id"] for p in result["prescriptions"]]
    for id_ in fired:
        if id_ not in CORE and id_ not in barred:
            parts.append(_part(id_, found[id_], core=False))
    for id_ in EXTRAS:
        if id_ in found and id_ not in fired and id_ not in barred:
            if id_ == "S-5" and ("MC-1" in {p["id"] for p in parts} or "T-1" in fired):
                continue
            if id_ == "MC-1" and ("T-1" in fired or "S-5" in fired):
                continue
            parts.append(_part(id_, found[id_], core=False))
    for extra in extra_suggestions or []:
        parts.append(_part(extra["id"], extra, core=False))
    matched = _intent_match(search, intent, kind)
    # What the winners do that this page does not, only from pages that were read. A gap the comparison observed in
    # them becomes a part; one it only inferred is offered, not selected.
    inferred: list[dict[str, Any]] = []
    asked = [] if "S-2" in barred else _questions_asked(signals, page_evidence, prompt, excluded)
    if winners_for and facts.get("outline"):
        winners = winners_for(search, intent, chosen["url"], kind["name"], facts["outline"], asked)
        for n, gap in enumerate((winners.get("comparison") or {}).get("gaps") or [], start=1):
            (parts if gap["basis"] == "observed" else inferred).append(_gap_part(n, gap, read_intent))
    if matched:
        parts.insert(0, matched)

    # A core part with nothing from the page read can still be built from the topic's paired question.
    have = {p["id"] for p in parts}
    if "A-1" in barred:
        left_out.append({"id": "A-1", "name": PART_NAMES["A-1"], "reason": barred["A-1"]})
    elif "A-1" not in have and prompt:
        parts.insert(
            sum(1 for p in parts if p["id"] in _LEADS),
            {
                "id": "A-1", "name": PART_NAMES["A-1"], "core": True, "confirmed_by_rule": False,
                "title": f"Answer “{prompt}” at the top of the page",
                "why": ("This is the question set for this action. The AI platforms have not been asked it yet. " if own_prompt else "This is the question the topic's paired prompt asks the AI platforms. ") + skipped.get("A-1", ""),
                "steps": [
                    f"The question: “{prompt}”.",
                    "Write a two to three sentence answer, in plain words a customer would use, directly under the main heading.",
                    "Use only facts already true of this page and product.",
                ],
                "evidence": [],
                "action_type": ACTION_TYPES["A-1"], "benefit": BENEFITS["A-1"][0], "benefit_why": BENEFITS["A-1"][1],
            },
        )
    elif "A-1" not in have:
        left_out.append({"id": "A-1", "name": PART_NAMES["A-1"], "reason": skipped.get("A-1", "No paired question for this topic.")})
    if "S-1" in barred:
        left_out.append({"id": "S-1", "name": PART_NAMES["S-1"], "reason": barred["S-1"]})
    elif "S-1" not in have:
        left_out.append({"id": "S-1", "name": PART_NAMES["S-1"], "reason": "The page's title and main heading already say the phrasing people search, or no longer phrasing shows for it."})
    if "P-1" in barred and "P-1" in found:
        left_out.append({"id": "P-1", "name": PART_NAMES["P-1"], "reason": barred["P-1"]})
    # Questions people ask about the term that the page does not answer, whether or not it already has an FAQ.
    # A rule that found an FAQ to mark up found an FAQ.
    has_faq = bool(facts.get("has_faq")) or "V-7" in found
    checked = ((winners or {}).get("comparison") or {}).get("questions")
    if checked and checked["missing"] and "S-2" not in barred:
        parts[:] = [p for p in parts if p["id"] != "S-2"]  # The questions that were checked replace a list that was not.
        idx = next((i for i, p in enumerate(parts) if p["id"] not in ("A-1", "S-1", *_LEADS)), len(parts))
        parts.insert(idx, _questions_part(checked, has_faq))
        have.add("S-2")
    elif not checked and "S-2" not in have and "S-2" not in barred:
        # Fallback when winners_for or outline is absent: still surface DataForSEO PAA + GSC questions.
        existing_faq_qs = {
            " ".join(str(q).lower().split())
            for q in ((facts.get("outline") or {}).get("faq_list") or [])
        }
        seen_asked: set[str] = set()
        fallback_items: list[dict[str, Any]] = []
        for item in asked:
            if item.get("source") not in ("people_also_ask", "search_console"):
                continue
            norm = " ".join(str(item.get("question") or "").lower().split())
            if not norm or norm in seen_asked or (has_faq and norm in existing_faq_qs):
                continue
            seen_asked.add(norm)
            fallback_items.append(
                {
                    "question": item["question"],
                    "source": item["source"],
                    "source_name": (
                        "People also ask, on the results page"
                        if item["source"] == "people_also_ask"
                        else "a search this page shows for"
                    ),
                    "detail": item.get("detail"),
                    "why": "",
                }
            )
        if fallback_items:
            idx = next((i for i, p in enumerate(parts) if p["id"] not in ("A-1", "S-1", *_LEADS)), len(parts))
            parts.insert(
                idx,
                _questions_part(
                    {"checked": len(fallback_items), "missing": fallback_items[:5]},
                    has_faq,
                ),
            )
            have.add("S-2")
    if "S-2" not in have and has_faq and "S-2" not in barred:
        left_out.append({"id": "S-2", "name": PART_NAMES["S-2"], "reason": (
            f"The page already has an FAQ, and it answers all {checked['checked']} of the questions found for this search." if checked
            else "The page already has an FAQ. No question people ask about this search was found to check it against."
        )})
    elif "S-2" not in have and "V-7" not in have:
        if has_faq:
            left_out.append({"id": "S-2", "name": PART_NAMES["S-2"], "reason": barred["S-2"]})
        elif "S-2" in barred:
            left_out.append({"id": "S-2", "name": PART_NAMES["S-2"], "reason": barred["S-2"]})
        elif prompt:
            idx = next((i for i, p in enumerate(parts) if p["id"] not in ("A-1", "S-1", *_LEADS)), len(parts))
            parts.insert(
                idx,
                {
                    "id": "S-2", "name": PART_NAMES["S-2"], "core": True, "confirmed_by_rule": False,
                    "title": "Add a short FAQ",
                    "why": "No question-shaped search shows for the page, so the topic's paired question is the starting point. " + skipped.get("S-2", ""),
                    "steps": [
                        f"Start with the question customers ask AI platforms: “{prompt}”.",
                        "Add three to five questions a customer would ask before buying, each answered in one to three sentences.",
                    ],
                    "evidence": [],
                    "action_type": ACTION_TYPES["S-2"], "benefit": BENEFITS["S-2"][0], "benefit_why": BENEFITS["S-2"][1],
                }
            )
        else:
            reason = skipped.get("S-2", "No question to base an FAQ on.")
            left_out.append({"id": "S-2", "name": PART_NAMES["S-2"], "reason": reason})

    before = {p["id"] for p in parts}
    parts = _merge_overlaps(parts, left_out, kind["type"] in ac.INFORMATIONAL_PAGES and read_intent and intent.get("primary") == serp_intent.INFORMATIONAL)
    merged = before - {p["id"] for p in parts}  # covered by another part, so not offered again as an extra
    for p in parts:
        if p["id"] == "S-2":
            _faq_design(p, has_faq, kind)
            if not has_faq and kind["type"] in ac.COMMERCIAL_PAGES:
                ideas.append({"kind": "pitch", "term": search, "impressions": None, "position": None,
                              "why": f"Questions people ask about “{search}” are not answered on this {kind['name'].lower()}, and it has no FAQ section. If the layout cannot change, a site FAQ page is something to propose to the client."})
    seen = {p["id"] for p in parts}
    # Suggestions the page read produced that are not in the action: offered to add, never repeated elsewhere.
    optional = [_part(s["id"], s, core=False) for s in result["suggestions"] if s["id"] not in seen and s["id"] not in merged and s["id"] not in NOT_OFFERED and s["id"] not in barred]
    # The site's own FAQ page, when this page does not link to it: part of the FAQ work when there is some, offered otherwise.
    for id_ in NOT_BY_COUNT:
        if id_ in found:
            left_out.append({"id": id_, "name": PART_NAMES.get(id_) or found[id_].get("title") or id_, "reason": barred[id_]})
    optional.extend(inferred)
    # Markup for an FAQ the page already has: offered, never selected for the person.
    optional.extend(_part(id_, found[id_], core=False) for id_ in NOT_DEFAULT if id_ in found)
    faq_link = _faq_page_link(db, client, site, chosen["url"])
    if faq_link and "S-2" in seen:
        parts.insert(next(i for i, p in enumerate(parts) if p["id"] == "S-2") + 1, faq_link)
    elif faq_link:
        optional.append(faq_link)
    if read_intent and no_top_answer and (prompt or "A-1" in found):
        optional.insert(0, {
            "id": "PC-1", "name": "Add a brief clarification", "core": False, "confirmed_by_rule": False,
            "title": "Add a one or two sentence clarification, only if it helps a buyer",
            "why": "A short line that clears up what the product or service is can help someone deciding. It is not an answer to the whole question, and it does not go above the buying information.",
            "steps": ["Write one or two sentences in the page's existing description area.", "Say only what is true of what is sold.", "Do not move or push down the price, options or call to action."],
            "evidence": [], "action_type": "Clarify product or service positioning", "benefit": "Conversion", "benefit_why": "A buyer who understands what the product is decides faster.",
        })
    # With no results page read, the parts that depend on intent are held, not dropped: they are shown as they would be and
    # cannot be approved until the results page is read.
    held = [] if read_intent else [
        {**_part(id_, found[id_], core=id_ in CORE), "held": True, "held_reason": barred[id_]}
        for id_ in found if id_ in barred and id_ in INTENT_DEPENDENT
    ]
    return finish(parts, left_out, optional, mismatch=False, observations=result["observations"], held=held)


def _questions_asked(signals: dict[str, Any] | None, page_evidence: dict[str, Any] | None, prompt: str, excluded: list[str] | None = None) -> list[dict[str, Any]]:
    """The questions people ask about the term, each with where it was seen: the results page's "People also ask",
    question-shaped searches this page shows for, and the watchlist keyword's paired AI prompt.

    A question-shaped search needs enough impressions to matter and has to be short enough to be a question: an exam question of
    ninety words with 16 impressions was once offered as an FAQ entry. A question using an excluded term is never offered."""
    from app.services.target_signals import _is_question

    ok = lambda text, n=None: term_rules.usable_question(text, n) and not term_rules.excluded_by(text, excluded)  # noqa: E731
    asked = [{"question": q, "source": "people_also_ask", "detail": None} for q in (signals or {}).get("questions") or [] if ok(str(q))]
    for q in (page_evidence or {}).get("page_queries") or []:
        if _is_question(q.get("query") or "") and ok(q["query"], int(q.get("impressions") or 0)):
            asked.append({"question": q["query"], "source": "search_console", "detail": f"{int(q.get('impressions') or 0):,} impressions"})
    if prompt and ok(prompt):
        asked.append({"question": prompt, "source": "prompt", "detail": None})
    return asked


def _merge_overlaps(parts: list[dict[str, Any]], left_out: list[dict[str, str]], informational: bool) -> list[dict[str, Any]]:
    """One part for each place on the page. Three parts that each rewrite the opening, and two that each rewrite the title, were
    most of what made a task slow to read.

    The opening: the part that matches the page to the searcher says how to open it, so a second rewrite of the opening is dropped.
    On an article or glossary page that part already says to answer in the first sentences, so the paired question is dropped too.
    The title: the searched phrasing is folded into the title and description rewrite, which is where it is used.
    """
    by_id = {p["id"]: p for p in parts}
    drop: dict[str, str] = {}
    if "IM-1" in by_id:
        if "P-1" in by_id:
            drop["P-1"] = "Covered by the first part, which already says how the page should open. One rewrite of the opening, not two."
        if informational and "A-1" in by_id:
            drop["A-1"] = "Covered by the first part, which already says to answer in the first sentences. One rewrite of the opening, not two."
    elif "A-1" in by_id and "P-1" in by_id:
        drop["P-1"] = "Covered by the answer at the top. One rewrite of the opening, not two."
    meta = by_id.get("MC-1") or by_id.get("S-5") or by_id.get("T-1")
    phrasing = by_id.get("S-1")
    if meta and phrasing:
        terms = [line for line in phrasing["steps"] if not line.startswith("Today the title reads")]
        meta["steps"] = [*meta["steps"], "Searched phrasing to work in where it reads naturally:", *terms]
        meta["evidence"] = [*meta["evidence"], *phrasing["evidence"]]
        if phrasing.get("protect"):
            meta["protect"] = phrasing["protect"]
        drop["S-1"] = f"Folded into “{meta['name']}”: the phrasing is used in the title and description, so it is one piece of work."
    for id_, reason in drop.items():
        left_out.append({"id": id_, "name": by_id[id_]["name"], "reason": reason})
    return [p for p in parts if p["id"] not in drop]


def _faq_design(part: dict[str, Any], has_faq: bool, kind: dict[str, Any]) -> None:
    """Say whether the FAQ work is a copy swap or needs the layout changed. A strategist should not have to open the page to find out."""
    if has_faq:
        part["design"] = "copy"
        part["steps"] = ["Copy change only: the page already has an FAQ section, so these go into it.", *part["steps"]]
    else:
        part["design"] = "layout"
        part["steps"] = [f"Needs a layout change: this {kind['name'].lower()} has no FAQ section. Agree where one can go before writing, or skip this.", *part["steps"]]


def _questions_part(checked: dict[str, Any], has_faq: bool) -> dict[str, Any]:
    """The FAQ part, built from questions that were found for the term and checked against the page."""
    missing = checked["missing"]
    n = len(missing)
    steps = []
    for q in missing:
        seen_in = q["source_name"] + (f" ({q['detail']})" if q.get("detail") and q["source"] == "search_console" else f": {q['detail']}" if q.get("detail") else "")
        steps.append(f"“{q['question']}” Seen in: {seen_in}." + (f" {q['why']}" if q.get("why") else ""))
    steps.append("Answer each in one to three sentences, in the words you would use to a customer, using only facts already true of this page.")
    # No markup step: FAQ markup is not a default lever. Where a page's existing FAQ has markup, keeping the two in step is noted.
    steps.append("Add them to the page's existing FAQ. If that FAQ has markup, add them there too so the two stay in step." if has_faq else "Put them in a short FAQ section on the page.")
    sources = list(dict.fromkeys(q["source_name"] for q in missing))
    return {
        "id": "S-2", "name": "Add the missing questions to the FAQ" if has_faq else PART_NAMES["S-2"], "core": True, "confirmed_by_rule": False,
        "title": f"Add {n} missing question{'s' if n != 1 else ''} to the page's FAQ" if has_faq else f"Add a short FAQ with {n} question{'s' if n != 1 else ''} people ask",
        "why": (
            f"{checked['checked']} questions people ask about this search were checked against the page, and it does not answer {'this one' if n == 1 else f'these {n}'}. "
            + ("The page has an FAQ already, so they are added to it." if has_faq else "The page has no FAQ.")
            + " Which questions are missing is a model's reading of the page, not a rule: check each before writing."
        ),
        "steps": steps,
        "evidence": [f"{checked['checked']} questions checked, {n} not answered on the page", "Where the missing ones were seen: " + "; ".join(sources)],
        "action_type": ACTION_TYPES["S-2"], "benefit": BENEFITS["S-2"][0], "benefit_why": BENEFITS["S-2"][1],
    }


def _faq_page_link(db: Session, client: Client, site: dict[str, str] | None, page: str) -> dict[str, Any] | None:
    """A part that links this page to the site's FAQ page, when the crawl holds one and no in-content link to it from this page."""
    return find_faq_page(db, client, site, page)


def _opening_text(result: dict[str, Any]) -> str | None:
    facts = result.get("page_facts") or {}
    return facts.get("h1")


#: A part's evidence is cut to this many lines in the task. The rest stays on the engine's screen.
EVIDENCE_LINES = 3


def goal(bundle: dict[str, Any]) -> str:
    """One or two sentences: what is being updated and why. The strategist's note leads when there is one."""
    chosen, term = bundle["chosen"], bundle["search"]
    ctx = bundle.get("context") or {}
    lead = f"Strategist note: {bundle['note']}\n" if bundle.get("note") else ""
    if not int(chosen.get("impressions") or 0):
        basis = "It does not show for this term yet: this is a target set for the page, not a search it already gets."
    else:
        basis = f"It was shown {int(chosen['impressions']):,} times for it over three months, at an average position of {chosen['position']}."
    kind = ((ctx.get("page_type") or {}).get("name") or "page").lower()
    return f"{lead}Help this {kind} be found and chosen for “{term}”. {basis}"


def draft(bundle: dict[str, Any], month: str) -> dict[str, Any]:
    """The bundle as the task body: the goal, the copy updates, what is optional, and the data kept short at the foot.

    The task used to carry every part's steps and every line of evidence, which took a strategist thirty to forty-five minutes to
    read. Findings (which searches fell, whether rankings or demand moved) ask for no change, so they are data and not checklist.
    """
    parts = bundle["parts"]
    chosen = bundle["chosen"]
    ctx = bundle.get("context") or {}
    term = bundle["search"]
    path = bundle["page"].split("//", 1)[-1].split("/", 1)[-1]
    investigation = any(p["id"] == "TI-1" for p in parts)
    work = [p for p in parts if p.get("section", section_of(p["id"])) != DATA]
    findings = [p for p in parts if p.get("section", section_of(p["id"])) == DATA]
    steps: list[str] = []
    for i, p in enumerate(work, start=1):
        steps.append(f"# {i}. {heading(p)}")
        steps.extend(p["steps"])
    if int(chosen.get("impressions") or 0):
        evidence = [f"{chosen['impressions']:,} impressions for “{term}” over three months, average position {chosen['position']}"]
    else:
        evidence = [f"No impressions for “{term}” yet: a target term"]
    for p in findings:
        evidence.append(f"Finding: {p['name']}. {p.get('why') or ''}".strip())
        evidence.extend(f"  {line}" for line in p["steps"] if "”:" in line)
    for p in work:
        evidence.extend(f"{p['name']}: {line}" for line in p["evidence"][:EVIDENCE_LINES])
        # Where the change lands, when it is anything but an ordinary edit to this one page.
        if p.get("scope") and (p["scope"] != ac.PAGE_SPECIFIC or p.get("note", "").startswith(("Use this page's own", "Template constraint unverified"))):
            evidence.append(f"{p['name']}: {p['scope']}. {p['note']}")
    if ctx:
        evidence.append(serp_intent.describe(ctx["intent"]))
        evidence.append(f"Page type: {ctx['page_type']['name']}. Fit with the search: {ctx['fit']['level']}.")
        evidence.append(f"Crawl status: {ctx['evidence']['crawl_status_name']}. {ctx['evidence']['summary']}")
        evidence.extend(f"Unverified: {line}" for line in ctx["evidence"]["unverified"][:EVIDENCE_LINES])
        if ctx.get("excluded_terms"):
            evidence.append("Excluded terms, not to be used: " + ", ".join(ctx["excluded_terms"]))
        if ctx.get("site_notes"):
            evidence.append(f"Site notes: {ctx['site_notes'][:400]}")
        # The client's tone and style notes are applied by the drafting tools. Pasted here they were sixty lines nobody read.
    if investigation:
        title = f"Investigate crawler access: /{path}"
        why = f"Our reader could not fetch this page, so nothing on it was judged. {parts[0]['why']}"
        done_when = "It is known whether the block affects search engines, and our reader can fetch the page or the reason it cannot is recorded."
        metric = "Whether the page is read on the next site crawl, and what Search Console's URL Inspection reports for it"
    else:
        title = f"Growth action: /{path} for “{term}”"
        why = goal(bundle)
        optional = any(p.get("section") == OPTIONAL for p in work)
        done_when = "The copy updates are live on the page." + (" Each optional item is done or deliberately skipped." if optional else "")
        metric = f"Clicks, impressions and position for “{term}” in Search Console, and whether the AI platforms cite the page in next month's LLM visibility run"
    return {
        "month": month,
        "kind": "growth_action",
        "rule_id": "GA",
        # The term the action was built on. Storing the watchlist keyword here labelled a task "mnpi" that was judged for "mnpi meaning".
        "search": term,
        "page": bundle["page"],
        "title": title,
        "why": why,
        "steps": steps,
        "done_when": done_when,
        "metric": metric,
        "evidence": evidence,
    }


def heading(part: dict[str, Any]) -> str:
    """A part's name as its checklist heading. An optional part says so, so nobody treats it as owed."""
    name = part["name"]
    return f"Optional: {name}" if part.get("section", section_of(part["id"])) == OPTIONAL and not name.lower().startswith("optional") else name
