"""Client-defined page priorities. No URL guesses or inference of lead losses."""

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.ingestion.crawler.identity import crawl_key
from app.models.config import ClientConversionPage, ClientPageStage
from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink
from app.models.decision import KeywordTarget
from app.models.watch_target import WatchTarget


def planning_context(db: Session, client_id: UUID, crawl_date: date) -> dict[str, dict[str, Any]]:
    offers = {url for (url,) in db.query(ClientConversionPage.normalized_url).filter_by(client_id=client_id)}
    stages = dict(db.query(ClientPageStage.normalized_url, ClientPageStage.stage).filter(
        ClientPageStage.client_id == client_id, ClientPageStage.confirmed_at.isnot(None),
        ClientPageStage.stage.in_(("tofu", "mofu", "bofu")),
    ).all())
    # Watchlist changes also write KeywordTarget, including clearing excluded terms.
    targets = {crawl_key(url) for (url,) in db.query(KeywordTarget.target_url).filter_by(
        client_id=client_id, priority=True, source="confirmed",
    ) if url}
    targets.update(crawl_key(url) for (url,) in db.query(WatchTarget.target_url).filter_by(
        client_id=client_id, kind="prompt", priority=True, state="existing",
    ) if url)

    linked = set()
    if offers and (stages or targets):
        link = FactCrawlInternalLink
        linked = {url for (url,) in db.query(link.from_url).filter(
            link.client_id == client_id, link.snapshot_date == crawl_date,
            link.source == CRAWL_SOURCE_FIRST_PARTY, link.in_content.is_(True),
            link.is_template.is_(False), link.to_url.in_(offers), link.from_url != link.to_url,
        ).distinct()}

    result = {}
    for url in offers | targets | stages.keys():
        conversion = url in offers
        ready = stages.get(url) == "bofu"
        if conversion:
            reason = "The client designated this as a conversion page."
            step = "Test the conversion on the live page and verify that it is recorded."
        else:
            if ready:
                reason = "The team marked this page for visitors ready to buy."
            elif url in targets:
                reason = "This page is the target for a priority search term or AI prompt."
            elif stages[url] == "mofu":
                reason = "The team marked this page for visitors comparing options."
            else:
                reason = "The team marked this page for visitors starting their research."
            if url in linked:
                step = "The crawl found a link in the content to a conversion page. Test the destination and check that the offer fits the visitor."
            elif offers:
                step = "No direct link to a configured conversion page was seen in the content. Check for a relevant next step, including calls or forms on this page."
            else:
                step = "Check that the page matches visitor intent and offers a clear next step."
        result[url] = dict(reason=reason, conversion=conversion, priority_page=conversion or ready or url in targets, next_step=step)
    return result


def planning_focus(db: Session, client_id: UUID, today: date) -> str | None:
    """Use this work month's human choice first, even while reading an older crawl."""
    from app.models.client_focus import FOCUSES, ClientFocus
    from app.models.decision import MonthlyRecord

    selected = db.query(ClientFocus.focus).filter_by(client_id=client_id, month=today.replace(day=1)).scalar()
    if selected in FOCUSES:
        return selected
    constraint = db.query(MonthlyRecord.constraint_name).filter_by(
        client_id=client_id, month=today.strftime("%Y-%m"),
    ).scalar()
    return constraint if constraint in FOCUSES else None
