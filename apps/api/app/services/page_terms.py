"""The searches a page shows for, so a person can choose which one a page's action is for.

A page picked from the Traffic or Leads list has no search of its own. The engine used to pick one
silently (the busiest non-brand search); this lists them with what is known about each, and the
person chooses. Position, impressions and clicks are Search Console's for this page over the three
months being read. Volume is the keyword database's monthly figure, and only exists for terms that
have been priced (tracked keywords and the gaps bought for them): it is None everywhere else, never guessed.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.decisions import traffic_candidates, visibility_candidates
from app.models.client import Client
from app.models.gsc import FactGscQueryPage
from app.models.seranking import FactSerKeyword, FactSerKeywordMetric

MAX_TERMS = 50


def _volumes(db: Session, client: Client, terms: list[str]) -> dict[str, int]:
    """Monthly volume by term, where the keyword database or the rank tracker has one."""
    if not terms:
        return {}
    found: dict[str, int] = {}
    tracked = (
        db.query(func.lower(func.trim(FactSerKeyword.keyword)), func.max(FactSerKeyword.volume))
        .filter(FactSerKeyword.client_id == client.id, func.lower(func.trim(FactSerKeyword.keyword)).in_(terms), FactSerKeyword.volume.isnot(None))
        .group_by(func.lower(func.trim(FactSerKeyword.keyword)))
        .all()
    )
    priced = (
        db.query(func.lower(func.trim(FactSerKeywordMetric.keyword)), func.max(FactSerKeywordMetric.volume))
        .filter(
            FactSerKeywordMetric.client_id == client.id,
            func.lower(func.trim(FactSerKeywordMetric.keyword)).in_(terms),
            FactSerKeywordMetric.volume.isnot(None),
        )
        .group_by(func.lower(func.trim(FactSerKeywordMetric.keyword)))
        .all()
    )
    for text, volume in [*tracked, *priced]:  # the keyword database's figure wins where both have one
        found[text] = round(float(volume))
    return found


def for_page(db: Session, client: Client, month: str, page: str, *, with_lost: bool = False) -> list[dict[str, Any]]:
    """The page's searches, busiest first. `with_lost` adds the clicks each lost, three months against the three before."""
    year, mon = int(month[:4]), int(month[5:7])
    start, end = visibility_candidates.windows(date(year, mon, 1))["current"]
    q = func.lower(func.trim(FactGscQueryPage.query))
    rows = (
        db.query(
            q.label("q"),
            func.sum(FactGscQueryPage.impressions),
            func.sum(FactGscQueryPage.clicks),
            func.sum(FactGscQueryPage.average_position * FactGscQueryPage.impressions),
        )
        .filter(
            FactGscQueryPage.client_id == client.id,
            FactGscQueryPage.normalized_url == page,
            FactGscQueryPage.date >= start,
            FactGscQueryPage.date <= end,
        )
        .group_by("q")
        .order_by(func.sum(FactGscQueryPage.impressions).desc(), q)
        .limit(MAX_TERMS)
        .all()
    )
    rows = [(text, float(imp or 0), float(clk or 0), float(weighted or 0)) for text, imp, clk, weighted in rows if text and float(imp or 0) > 0]
    lost = {r["query"]: r["clicks_lost"] for r in traffic_candidates.queries_lost(db, client, month, page, limit=500)} if with_lost else {}
    volumes = _volumes(db, client, [text for text, *_ in rows])
    brand = visibility_candidates.brand_keys(client)
    return [
        {
            "query": text,
            "position": round(weighted / imp, 1),
            "impressions": round(imp),
            "clicks": round(clk),
            "clicks_lost": lost.get(text) if with_lost else None,
            "volume": volumes.get(text),
            "brand": visibility_candidates.is_brand(text, brand),
        }
        for text, imp, clk, weighted in rows
    ]
