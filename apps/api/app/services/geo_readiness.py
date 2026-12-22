"""Technical readiness from the site's own HTML, links and robots policies.

Both a quick audit and a site crawl use the same rubric. Missing observations
are excluded from the relevant denominator. AI response data never enters it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from sqlalchemy.orm import Session

from app.core.urls import is_pagination
from app.ingestion.crawler.fetch import SEARCH_BOTS
from app.models.client import Client
from app.models.crawl import (
    CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink, FactCrawlPageIssue,
    FactCrawlPageSchema, FactCrawlPageSnapshot,
)
from app.services import schema_audit

WEIGHTS = {"entity": 20, "extractability": 20, "schema": 20, "crawler": 15, "trust": 15, "links": 10}
LABELS = {
    "entity": "Entity clarity", "extractability": "Content extractability",
    "schema": "Structured data", "crawler": "AI search access",
    "trust": "Authorship and sources", "links": "Contextual links",
}


@dataclass
class Page:
    url: str
    title: str | None
    description: str | None
    sections: list[dict] | None
    linked: bool | None
    blocks: list[Any] = field(default_factory=list)
    micro: set[str] = field(default_factory=set)
    errors: int = 0

    def add_markup(self, block: Any) -> None:
        # A single @graph generates one database row for each of its types.
        if block.parse_error:
            self.errors += 1
        elif block.syntax == "json_ld":
            if isinstance(block.raw, (dict, list)) and block.raw and block.raw not in self.blocks:
                self.blocks.append(block.raw)
        elif block.schema_type:
            self.micro.add(block.schema_type)


def _issue(url: str | None, problem: str, fix: str) -> dict:
    return {"url": url, "text": problem, "problem": problem, "fix": fix, "subject": None if url else "The site"}


def _signal(key: str, values: list[float], note: str, items: list[dict], **detail: Any) -> dict:
    score = round(sum(values) / len(values)) if values else None
    return {
        "key": key, "label": LABELS[key], "weight": WEIGHTS[key], "score": score,
        "measured": score is not None, "detail": {"pages": len(values), **detail},
        "note": note, "summary": None, "items": items, "affected": len(items),
    }


def _site_organizations(page: Page) -> list[dict]:
    """Use publisher and business declarations, excluding organizations merely mentioned.

    A JSON-LD graph can put an organization directly inside mentions or reference
    a standalone node by @id. A publisher can also be mentioned on its own page.
    """
    standalone: list[dict] = []
    owners: list[dict] = []
    mentioned_ids: set[str] = set()
    owner_ids: set[str] = set()

    def node_id(node: dict) -> str:
        ref = node.get("@id")
        if isinstance(ref, str) and ref.strip():
            try:
                return urljoin(page.url, ref)
            except ValueError:
                pass
        return ""

    def visit(value: Any, role: str = "@graph") -> None:
        if isinstance(value, list):
            for item in value:
                visit(item, role)
        elif isinstance(value, dict):
            if role in ("mentions", "citation"):
                if ref := node_id(value):
                    mentioned_ids.add(ref)
                return
            types = schema_audit._types(value)
            if role in ("publisher", "copyrightHolder", "provider"):
                if ref := node_id(value):
                    owner_ids.add(ref)
                if types & schema_audit._ORG_TYPES:
                    owners.append(value)
            elif role == "@graph" and types & schema_audit._ORG_TYPES:
                standalone.append(value)
            for key, child in value.items():
                if key == "@context":
                    continue
                if key == "mainEntity" and "AboutPage" in types:
                    visit(child, "publisher")
                else:
                    visit(child, key)

    visit(page.blocks)
    excluded = mentioned_ids - owner_ids
    return owners + [node for node in standalone if node_id(node) not in excluded]


def _entity(pages: list[Page], *, single: bool) -> dict:
    # A site's Organization can be declared once, usually on its homepage.
    # Inspect parsed properties only, never source strings from malformed blocks.
    items = []
    titles = descriptions = 0
    scores = []
    names = set()
    phone = address = profile = False
    for p in pages:
        title, description = bool((p.title or "").strip()), bool((p.description or "").strip())
        titles += title
        descriptions += description
        scores.append(25 * (title + description))
        if not title or not description:
            items.append(_issue(p.url, "Missing " + " and ".join(k for k, v in (("title", title), ("description", description)) if not v) + ".",
                                "Identify the page and its subject in the title and meta description."))
        for node in _site_organizations(p):
            org_url = schema_audit._text(node.get("url") or node.get("@id"))
            try:
                if org_url and schema_audit._host(urljoin(p.url, org_url)) != schema_audit._host(p.url):
                    continue
            except ValueError:
                continue
            name = schema_audit._text(node.get("name"))
            if name:
                names.add(" ".join(name.casefold().split()))
            phone |= bool(schema_audit._text(node.get("telephone")))
            address |= bool(schema_audit._address(node.get("address")))
            profile |= bool(schema_audit._text(node.get("sameAs")))
    if pages and len(names) != 1:
        items.append(_issue(pages[0].url if single else None, "Organization names differ." if names else "No organization name in the parsed markup.",
                            "Use a consistent name for the organization in the site's structured data."))
    if pages and not (phone or address or profile):
        items.append(_issue(pages[0].url if single else None, "No organization phone, address or profile found in the parsed markup.",
                            "Include a published contact detail or an official profile where the organization is described."))
    n = len(pages)
    identity = 25 * (len(names) == 1) + 25 * (phone or address or profile)
    return _signal("entity", [score + identity for score in scores],
                   "25% each for title coverage, description coverage, a consistent organization name and contact or profile evidence.",
                   items, title_share=round(titles / n, 2) if n else None, description_share=round(descriptions / n, 2) if n else None,
                   phone_in_markup=phone, address_in_markup=address, profile_in_markup=profile)


def _access(access: dict[str, list[str] | None], *, legacy: bool = False) -> dict:
    scores, items, blocked = [], [], set()
    for url, agents in access.items():
        if agents is None:
            continue
        denied_names = {a.lower() for a in agents}
        denied = [bot for bot in SEARCH_BOTS if bot.lower() in denied_names]
        scores.append(100 * (1 - len(denied) / len(SEARCH_BOTS)))
        blocked.update(denied)
        if denied:
            items.append(_issue(url, "Robots rules block " + ", ".join(denied) + ".",
                                "Check the search bot rules if you want this content to appear in AI search."))
    scope = "Only the crawl start URL was checked. " if legacy else ""
    return _signal("crawler", scores, scope + "Share of OAI-SearchBot and PerplexityBot permissions allowed by robots.txt on checked URLs. Training permissions are excluded.",
                   items, blocked=sorted(blocked), unknown=len(access) - len(scores))


def _signals(pages: list[Page], access: dict[str, list[str] | None], *, single_audit: dict | None = None, legacy: bool = False) -> list[dict]:
    values = defaultdict(list)
    items = defaultdict(list)
    registry = None if single_audit is not None else schema_audit.site_registry({p.url: p.blocks for p in pages})
    for p in pages:
        audit = single_audit or schema_audit.audit_page(p.url, p.title, p.blocks, p.micro, registry)
        schema = round(100 * audit["score"]) if audit["present"] else 0
        if p.errors:
            schema = 0
            problem = f"{p.errors} unreadable structured data block(s)."
        elif not audit["present"]:
            problem = "No typed structured data found."
        elif audit["missing_required"]:
            problem = "Missing " + ", ".join(audit["missing_required"]) + f" for a {audit['page_type']} page."
        else:
            problem = "Structured data has corrections or missing recommended types."
        values["schema"].append(schema)
        if schema < 100:
            items["schema"].append(_issue(p.url, problem, "Review this page's validation results in Machine readability."))

        if p.sections is not None:
            content = any(s.get("heading") and (s.get("first_paragraph") or s.get("has_list") or s.get("has_table")) for s in p.sections)
            values["extractability"].append(100 if content else 0)
            if not content:
                items["extractability"].append(_issue(p.url, "No heading followed by a paragraph, list or table in the HTML.",
                                                      "Put a concise answer or summary under a descriptive heading."))
        if p.linked is not None:
            values["links"].append(100 if p.linked else 0)
            if not p.linked:
                items["links"].append(_issue(p.url, "No in-content link to another page on this site.",
                                             "Link to a related page from the body where it helps readers."))
        if audit["page_type"] in ("editorial", "documentation"):
            attrs = ("author", "reviewedBy", "citation", "isBasedOn")
            named = any(schema_audit._text(node.get(k)) for node in schema_audit._nodes(p.blocks) for k in attrs)
            values["trust"].append(100 if named else 0)
            if not named:
                items["trust"].append(_issue(p.url, "No author, reviewer or source identified in the structured data.",
                                             "Identify the published author, reviewer or cited source in the article markup."))

    signals = {
        "entity": _entity(pages, single=single_audit is not None),
        "crawler": _access(access, legacy=legacy),
    }
    for key, note in (
        ("schema", "Average Machine readability score. Untyped or unreadable markup scores zero."),
        ("extractability", "Share of pages with a heading followed by a paragraph, list or table in the HTML."),
        ("links", "Share of pages linking from the body to another internal page."),
        ("trust", "Share of editorial and documentation pages with an author, reviewer or source in structured data. Other page types are excluded."),
    ):
        signals[key] = _signal(key, values[key], note, items[key])
    return [signals[k] for k in WEIGHTS]


def page_signals(page: Page, blocked: list[str] | None, audit: dict) -> list[dict]:
    return _signals([page], {page.url: blocked}, single_audit=audit)


def evaluate(db: Session, client: Client) -> tuple[list[dict], dict[str, list[dict]]]:
    """Score only successful indexable pages, using evidence from the same crawl."""
    linked = {u for (u,) in db.query(FactCrawlInternalLink.from_url).filter(
        FactCrawlInternalLink.client_id == client.id, FactCrawlInternalLink.source == CRAWL_SOURCE_FIRST_PARTY,
        FactCrawlInternalLink.from_url != FactCrawlInternalLink.to_url,
        FactCrawlInternalLink.in_content.is_(True), FactCrawlInternalLink.is_template.is_(False)).distinct()}
    pages = {}
    for s in db.query(
        FactCrawlPageSnapshot.normalized_url, FactCrawlPageSnapshot.title,
        FactCrawlPageSnapshot.description, FactCrawlPageSnapshot.sections,
    ).filter(
        FactCrawlPageSnapshot.client_id == client.id, FactCrawlPageSnapshot.source == CRAWL_SOURCE_FIRST_PARTY,
        FactCrawlPageSnapshot.indexable.is_(True), FactCrawlPageSnapshot.status_code.between(200, 299),
        FactCrawlPageSnapshot.soft_404.is_(False), FactCrawlPageSnapshot.blocked_by_robots.is_(False),
    ).order_by(FactCrawlPageSnapshot.normalized_url):
        url = s.normalized_url
        if (s.title is not None or s.description is not None) and not is_pagination(url):
            pages[url] = Page(url, s.title, s.description, s.sections, url in linked if s.sections is not None else None)
    for block in db.query(FactCrawlPageSchema).filter(FactCrawlPageSchema.client_id == client.id):
        if block.normalized_url in pages:
            pages[block.normalized_url].add_markup(block)
    issues = dict(db.query(FactCrawlPageIssue.issue_code, FactCrawlPageIssue.raw).filter(
        FactCrawlPageIssue.client_id == client.id, FactCrawlPageIssue.source == CRAWL_SOURCE_FIRST_PARTY,
        FactCrawlPageIssue.normalized_url.is_(None)).all())
    evidence = issues.get("ai_search_access")
    if evidence is not None:
        unknown = set(evidence.get("unknown", []))
        blocked = evidence.get("blocked", {})
        access = {u: None if u in unknown else blocked.get(u, []) for u in pages}
    else:
        root = f"https://{schema_audit._host(client.domain)}/robots.txt"
        agents = None if "robots_not_accessible" in issues else issues.get("ai_crawlers_blocked", {}).get("agents", [])
        access = {root: agents} if pages else {}
    signals = _signals(list(pages.values()), access, legacy=evidence is None)
    return signals, {s["key"]: s["items"] for s in signals}
