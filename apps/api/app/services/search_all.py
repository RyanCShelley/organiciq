"""All search: every term the site showed for in Google and Bing, not only the watchlist.

Clicks and impressions for Google are the property's own totals (Search Console's daily figures), which include the
searches Google does not list. Term counts, page one and the brand split can only come from the searches it does list,
so they are counted from those. Bing gives no property total, so its figures are the sum of its listed searches, over
the weeks that start inside the range.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.decisions.visibility_candidates import brand_keys, is_brand
from app.models.bing_stats import FactBingQueryStat
from app.models.client import Client
from app.models.gsc import FactGscDaily, FactGscQueryPage
from app.models.watchlist import WatchlistKeyword
from app.services.review_visibility import MIN_IMPRESSIONS_FOR_POSITION, key_of
from app.services.search_visibility import _bing_all, previous_range

TERMS_SHOWN = 500
ENGINES = ("google", "bing")
SCOPES = ("all", "brand", "non_brand", "watched", "unwatched")
METRICS = ("clicks", "impressions", "terms", "page_one")

Q_KEY = func.trim(func.regexp_replace(func.lower(FactGscQueryPage.query), r"\s+", " ", "g"))


def believed(row: dict | None) -> float | None:
    if not row or (row.get("impressions") or 0) < MIN_IMPRESSIONS_FOR_POSITION:
        return None
    return row.get("position")


def google_terms(db: Session, client: Client, first: date, last: date) -> dict[str, dict]:
    """Every search Search Console lists for the client in the range, by normalised search."""
    rows = (
        db.query(
            Q_KEY.label("k"),
            func.sum(FactGscQueryPage.impressions),
            func.sum(FactGscQueryPage.clicks),
            func.sum(FactGscQueryPage.average_position * FactGscQueryPage.impressions),
        )
        .filter(FactGscQueryPage.client_id == client.id, FactGscQueryPage.date >= first, FactGscQueryPage.date <= last)
        .group_by("k")
        .all()
    )
    out: dict[str, dict] = {}
    for k, impressions, clicks, weighted in rows:
        impressions = float(impressions or 0)
        out[key_of(k)] = {
            "impressions": impressions,
            "clicks": float(clicks or 0),
            "position": round(float(weighted or 0) / impressions, 1) if impressions else None,
        }
    return out


def site_totals(db: Session, client: Client, first: date, last: date) -> dict[str, int] | None:
    """The property's own clicks and impressions, or None when Search Console's daily figures are missing."""
    impressions, clicks, days = (
        db.query(func.sum(FactGscDaily.impressions), func.sum(FactGscDaily.clicks), func.count(FactGscDaily.id))
        .filter(FactGscDaily.client_id == client.id, FactGscDaily.date >= first, FactGscDaily.date <= last)
        .one()
    )
    if not days:
        return None
    return {"clicks": round(float(clicks or 0)), "impressions": round(float(impressions or 0))}


def summarise(rows: Iterable[dict]) -> dict[str, Any]:
    shown = [r for r in rows if (r.get("impressions") or 0) > 0]
    placed = [r for r in shown if r.get("position") is not None]
    pos_impressions = sum(r["impressions"] for r in placed)
    return {
        "terms": len(shown),
        "page_one": sum(1 for r in shown if believed(r) is not None and believed(r) <= 10),
        "clicks": round(sum(r["clicks"] for r in shown)),
        "impressions": round(sum(r["impressions"] for r in shown)),
        "position": round(sum(r["position"] * r["impressions"] for r in placed) / pos_impressions, 1) if pos_impressions else None,
    }


def watch_keys(db: Session, client: Client) -> set[str]:
    return {key_of(k) for (k,) in db.query(WatchlistKeyword.keyword).filter(WatchlistKeyword.client_id == client.id)}


def _google_side(db: Session, client: Client, terms: dict[str, dict], first: date, last: date, b_keys: list[str]) -> dict[str, Any]:
    total = summarise(terms.values())
    total["listed_clicks"], total["listed_impressions"] = total["clicks"], total["impressions"]
    site = site_totals(db, client, first, last)
    if site:
        total["clicks"], total["impressions"] = site["clicks"], site["impressions"]
    return {
        "total": total,
        "brand": summarise(v for k, v in terms.items() if is_brand(k, b_keys)),
        "non_brand": summarise(v for k, v in terms.items() if not is_brand(k, b_keys)),
        "site_totals": site is not None,
    }


def build(db: Session, client: Client, start: date, end: date) -> dict[str, Any]:
    ps, pe = previous_range(start, end)
    b_keys = brand_keys(client)
    watched = watch_keys(db, client)
    g_now, g_before = google_terms(db, client, start, end), google_terms(db, client, ps, pe)
    b_now, b_before = _bing_all(db, client, start, end), _bing_all(db, client, ps, pe)
    now, before = _google_side(db, client, g_now, start, end, b_keys), _google_side(db, client, g_before, ps, pe, b_keys)
    first_week, last_week = (
        db.query(func.min(FactBingQueryStat.week_start), func.max(FactBingQueryStat.week_start))
        .filter(FactBingQueryStat.client_id == client.id, FactBingQueryStat.week_start >= start, FactBingQueryStat.week_start <= end)
        .one()
    )
    return {
        "google": {
            "now": now["total"],
            "before": before["total"],
            "brand": {"now": now["brand"], "before": before["brand"]},
            "non_brand": {"now": now["non_brand"], "before": before["non_brand"]},
            #: False when the clicks and impressions had to be summed from listed searches.
            "site_totals": now["site_totals"],
            #: What the clicks and impressions count. Google and Bing are never added together, and are on
            #: different bases unless this says "listed_searches" for both.
            "basis": "site_totals" if now["site_totals"] else "listed_searches",
        },
        "bing": {
            "now": summarise(b_now.values()),
            "before": summarise(b_before.values()),
            "from": first_week.isoformat() if first_week else None,
            "to": (last_week + timedelta(days=6)).isoformat() if last_week else None,
            #: Bing has no property total: always the sum of the searches it lists.
            "basis": "listed_searches",
        },
        "watchlist": {
            "terms": len(watched),
            "google": summarise(g_now[k] for k in watched if k in g_now),
            "bing": summarise(b_now[k] for k in watched if k in b_now),
        },
        "brand_words": b_keys,
    }


def terms_behind(
    db: Session, client: Client, start: date, end: date, *, engine: str, scope: str = "all", metric: str = "terms", limit: int = TERMS_SHOWN
) -> dict[str, Any]:
    """The searches behind one number on the all-search table, biggest first."""
    source = google_terms(db, client, start, end) if engine == "google" else _bing_all(db, client, start, end)
    b_keys = brand_keys(client)
    watched = watch_keys(db, client)
    rows = []
    for k, v in source.items():
        if (v.get("impressions") or 0) <= 0:
            continue
        brand, is_watched, position = is_brand(k, b_keys), k in watched, believed(v)
        if (scope == "brand" and not brand) or (scope == "non_brand" and brand):
            continue
        if (scope == "watched" and not is_watched) or (scope == "unwatched" and is_watched):
            continue
        if metric == "page_one" and (position is None or position > 10):
            continue
        if metric == "clicks" and (v.get("clicks") or 0) <= 0:
            continue
        rows.append({"query": k, "impressions": round(v["impressions"]), "clicks": round(v["clicks"]), "position": position, "watched": is_watched, "brand": brand})
    lead = "impressions" if metric in ("impressions", "terms") else "clicks"
    rows.sort(key=lambda r: (-r[lead], -r["impressions"], r["query"]))
    return {"total": len(rows), "terms": rows[:limit]}
