"""Visibility candidates: searches where a page is close enough to a better position to be worth moving.

For a bucket on the watchlist (or the whole site), the engine lists up to 20 (search, page)
pairs, ranked by the extra clicks a move would be expected to bring. The filters rank and
label; they never hide. A pair that fails the strength test stays on the list as *possible*,
with the reason.

Bands, from the plan:
  rank 2 or 3     could reach 1
  rank 4 to 10    could reach the top 3
  rank 11 to 20   could reach page one (the upper half, position 5)

Expected extra clicks = impressions x (target CTR - current CTR) / 100, using the tool's
organic CTR benchmark. That benchmark is not monotone past position 7 (positions 11 to 14
read higher than 8 to 10), which would score "reach page one" as no gain at all, so it is
smoothed to never rise with position before use. The target positions are constants below,
shown on every row, so the assumption is visible and one line to change.

Impressions are summed over three complete months and compared with the three before.
Search Console's impression counts changed with Google's reporting change, so change in
impressions is only meaningful inside the period after it; position and clicks are steadier.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.decisions.ctr_curve import expected_ctr_percent
from app.models.client import Client
from app.models.gsc import FactGscDaily, FactGscQueryPage
from app.models.watchlist import WatchlistBucket, WatchlistKeyword

WINDOW_MONTHS = 3
LIST_SIZE = 20
#: Impressions over the window below which a pair is *possible*, not *strong*.
STRONG_MIN_IMPRESSIONS = 100


@dataclass(frozen=True)
class Band:
    key: str
    label: str
    low: int
    high: int
    target_position: int


BANDS = (
    Band("2-3", "Could reach 1", 2, 3, 1),
    Band("4-10", "Could reach the top 3", 4, 10, 3),
    Band("11-20", "Could reach page one", 11, 20, 5),
)


@lru_cache(maxsize=1)
def _smoothed() -> dict[int, float]:
    """The benchmark made non-increasing: a worse position never earns a higher CTR."""
    out: dict[int, float] = {}
    lowest = float("inf")
    for position in range(1, 21):
        lowest = min(lowest, expected_ctr_percent(float(position)))
        out[position] = lowest
    return out


def smoothed_ctr(position: float) -> float:
    curve = _smoothed()
    if position <= 1:
        return curve[1]
    if position >= 20:
        return curve[20]
    lower = int(position)
    return curve[lower] + (curve[lower + 1] - curve[lower]) * (position - lower)


def band_for(position: float) -> Band | None:
    rank = round(position)
    return next((b for b in BANDS if b.low <= rank <= b.high), None)


def expected_extra_clicks(impressions: float, position: float, band: Band) -> float:
    gain = smoothed_ctr(float(band.target_position)) - smoothed_ctr(position)
    return round(max(0.0, impressions * gain / 100), 1)


# ── windows ──────────────────────────────────────────────────────────────────


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    return date(year, month + 1, 1)


def windows(last_month_start: date) -> dict[str, tuple[date, date]]:
    """Three complete months ending with the month that starts on `last_month_start`."""
    start = add_months(last_month_start, -(WINDOW_MONTHS - 1))
    end = add_months(last_month_start, 1) - timedelta(days=1)
    return {
        "current": (start, end),
        "previous": (add_months(start, -WINDOW_MONTHS), start - timedelta(days=1)),
        "last_year": (add_months(start, -12), add_months(end + timedelta(days=1), -12) - timedelta(days=1)),
    }


# ── data ─────────────────────────────────────────────────────────────────────


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _contains(query: str, term: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", query) is not None


def _aggregate(
    db: Session, client_id: UUID, start: date, end: date, terms: list[str] | None
) -> dict[tuple[str, str], dict[str, float]]:
    q = func.lower(func.trim(FactGscQueryPage.query))
    query = db.query(
        q.label("q"),
        FactGscQueryPage.normalized_url,
        func.sum(FactGscQueryPage.impressions),
        func.sum(FactGscQueryPage.clicks),
        func.sum(FactGscQueryPage.average_position * FactGscQueryPage.impressions),
    ).filter(
        FactGscQueryPage.client_id == client_id,
        FactGscQueryPage.date >= start,
        FactGscQueryPage.date <= end,
    )
    if terms:
        query = query.filter(or_(*[q.like(_like(t), escape="\\") for t in terms]))
    out: dict[tuple[str, str], dict[str, float]] = {}
    for text, url, impressions, clicks, weighted in query.group_by("q", FactGscQueryPage.normalized_url).all():
        impressions = float(impressions or 0)
        if impressions <= 0:
            continue
        if terms and not any(_contains(text, t) for t in terms):
            continue
        out[(text, url)] = {
            "impressions": impressions,
            "clicks": float(clicks or 0),
            "position": float(weighted or 0) / impressions,
        }
    return out


def _site_totals(db: Session, client_id: UUID, start: date, end: date) -> dict[str, float]:
    row = (
        db.query(func.sum(FactGscDaily.impressions), func.sum(FactGscDaily.clicks), func.count(func.distinct(FactGscDaily.date)))
        .filter(FactGscDaily.client_id == client_id, FactGscDaily.date >= start, FactGscDaily.date <= end)
        .one()
    )
    return {"impressions": float(row[0] or 0), "clicks": float(row[1] or 0), "days": int(row[2] or 0)}


def _only(n: int) -> str:
    return f"only {n} impression{'' if n == 1 else 's'} in {WINDOW_MONTHS} months"


def _pct(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return round((current - previous) / previous * 100, 1)


def lookup_pair(db: Session, client: Client, month: str, search: str, page: str) -> dict[str, Any] | None:
    """The numbers for one (search, page) pair, worked out again here rather than taken from the caller."""
    year, mon = int(month[:4]), int(month[5:7])
    start, end = windows(date(year, mon, 1))["current"]
    key = " ".join(search.lower().split())
    row = _aggregate(db, client.id, start, end, [key]).get((key, page))
    if row is None:
        return None
    band = band_for(row["position"])
    return {
        "search": key,
        "page": page,
        "impressions": round(row["impressions"]),
        "clicks": round(row["clicks"]),
        "position": round(row["position"], 1),
        "band": band.key if band else None,
        "expected_extra_clicks": expected_extra_clicks(row["impressions"], row["position"], band) if band else 0.0,
    }


def _best_page_per_search(rows: dict[tuple[str, str], dict[str, float]]) -> dict[str, dict]:
    """One row per search: the page that gets the most impressions for it, and how many pages share it."""
    by_search: dict[str, list[tuple[str, dict[str, float]]]] = defaultdict(list)
    for (text, url), numbers in rows.items():
        by_search[text].append((url, numbers))
    best: dict[str, dict] = {}
    for text, pages in by_search.items():
        url, numbers = max(pages, key=lambda p: p[1]["impressions"])
        best[text] = {"url": url, "pages": len(pages), **numbers}
    return best


# ── brand searches ───────────────────────────────────────────────────────────


def brand_keys(client: Client) -> list[str]:
    """What a brand search contains: the name, the domain's name, and any other names people use.

    A search that names the business is navigation. No page or link change moves it, so the
    plan does not prescribe one (the same rule the settings' "other names the brand is searched by" serves).
    """
    # The domain is sometimes saved as a full address; without this the "name" came out as "https:".
    host = re.sub(r"^[a-z]+://", "", (client.domain or "").lower()).removeprefix("www.").split("/")[0].split(".")[0]
    names = [client.client_name or "", host.replace("-", " ").replace("_", " "), *(client.brand_aliases or [])]
    keys = {" ".join(n.lower().split()) for n in names}
    return sorted(k for k in keys if len(k) >= 3)


def is_brand(search: str, keys: list[str]) -> bool:
    return any(_contains(search, k) for k in keys)


# ── the list ─────────────────────────────────────────────────────────────────


def build(db: Session, client: Client, month: str, bucket_id: UUID | None = None) -> dict[str, Any]:
    """Candidates for the three months ending with `month` (YYYY-MM), within a bucket if one is given."""
    year, mon = int(month[:4]), int(month[5:7])
    span = windows(date(year, mon, 1))

    bucket = None
    terms: list[str] | None = None
    watch_terms: list[WatchlistKeyword] = []
    if bucket_id is not None:
        bucket = (
            db.query(WatchlistBucket)
            .filter(WatchlistBucket.id == bucket_id, WatchlistBucket.client_id == client.id)
            .one_or_none()
        )
        if bucket is None:
            raise LookupError("That bucket is not on this client's watchlist.")
        watch_terms = db.query(WatchlistKeyword).filter(WatchlistKeyword.bucket_id == bucket.id).all()
        terms = sorted({" ".join(k.keyword.lower().split()) for k in watch_terms})

    now = _best_page_per_search(_aggregate(db, client.id, *span["current"], terms))
    before = _best_page_per_search(_aggregate(db, client.id, *span["previous"], terms))
    year_ago = _best_page_per_search(_aggregate(db, client.id, *span["last_year"], terms))

    brand = brand_keys(client)
    candidates: list[dict[str, Any]] = []
    for text, row in now.items():
        band = band_for(row["position"])
        if band is None:
            continue
        branded = is_brand(text, brand)
        # A brand search stays on the list, labeled, with no gain: it is not a ranking problem.
        gain = 0.0 if branded else expected_extra_clicks(row["impressions"], row["position"], band)
        strong = row["impressions"] >= STRONG_MIN_IMPRESSIONS and not branded
        prior, last_year = before.get(text), year_ago.get(text)
        candidates.append(
            {
                "search": text,
                "page": row["url"],
                "pages_for_search": row["pages"],
                "impressions": round(row["impressions"]),
                "clicks": round(row["clicks"]),
                "position": round(row["position"], 1),
                "band": band.key,
                "band_label": band.label,
                "target_position": band.target_position,
                "expected_extra_clicks": gain,
                "strength": "strong" if strong else "possible",
                "brand": branded,
                "reason": (
                    "a brand search: people looking for the business by name, which no page change moves"
                    if branded
                    else None if strong else _only(round(row["impressions"]))
                ),
                "previous": None if prior is None else {"impressions": round(prior["impressions"]), "position": round(prior["position"], 1)},
                "impressions_change_pct": _pct(row["impressions"], prior["impressions"] if prior else None),
                "position_change": None if prior is None else round(prior["position"] - row["position"], 1),
                "last_year": None if last_year is None else {"impressions": round(last_year["impressions"]), "position": round(last_year["position"], 1)},
            }
        )

    candidates.sort(key=lambda c: (c["brand"], c["strength"] != "strong", -c["expected_extra_clicks"], -c["impressions"]))
    listed = candidates[:LIST_SIZE]

    unranked = []
    for keyword in sorted(watch_terms, key=lambda k: -(k.volume or 0)):
        key = " ".join(keyword.keyword.lower().split())
        if not any(_contains(text, key) for text in now) and (keyword.volume or 0) > 0:
            unranked.append(
                {
                    "keyword": keyword.keyword,
                    "volume": keyword.volume,
                    "strength": "possible",
                    "note": "No Google impressions for this term or any search containing it. No competitor was checked.",
                }
            )

    site = {name: _site_totals(db, client.id, *span[name]) for name in ("current", "previous")}
    last_year_days = _site_totals(db, client.id, *span["last_year"])["days"]

    return {
        "month": month,
        "window": {
            "from": span["current"][0].isoformat(),
            "to": span["current"][1].isoformat(),
            "previous_from": span["previous"][0].isoformat(),
            "previous_to": span["previous"][1].isoformat(),
            "months": WINDOW_MONTHS,
            "has_last_year": last_year_days > 0,
        },
        "bucket": None if bucket is None else {"id": str(bucket.id), "name": bucket.name, "terms": terms},
        "site_trend": {
            "impressions_change_pct": _pct(site["current"]["impressions"], site["previous"]["impressions"]),
            "clicks_change_pct": _pct(site["current"]["clicks"], site["previous"]["clicks"]),
        },
        "bands": [
            {"key": b.key, "label": b.label, "target_position": b.target_position,
             "count": sum(1 for c in candidates if c["band"] == b.key)}
            for b in BANDS
        ],
        "counts": {
            "strong": sum(1 for c in candidates if c["strength"] == "strong"),
            "possible": sum(1 for c in candidates if c["strength"] == "possible"),
            "listed": len(listed),
            "found": len(candidates),
            "brand": sum(1 for c in candidates if c["brand"]),
        },
        "candidates": listed,
        "unranked": unranked,
        "notes": [
            f"A search counts when its average position over {WINDOW_MONTHS} months is between 2 and 20. A pair with "
            f"under {STRONG_MIN_IMPRESSIONS} impressions is possible, not strong, and stays on the list.",
            "Expected extra clicks = impressions x (CTR at the target position - CTR now), from the organic CTR benchmark "
            "smoothed so a worse position never earns a higher CTR.",
            "Impression counts changed with Google's reporting change, so compare change in impressions only within "
            "the period after it; position and clicks are steadier.",
            "When a bucket is chosen, a search belongs to it if it contains one of the bucket's watchlist terms.",
            "A search that contains the client's name (or one of its other names) is a brand search: it stays on the list "
            "at the bottom, labeled, with no expected gain.",
        ],
    }


#: A bucket is thin when nothing in it is strong and fewer than this many searches are in reach.
THIN_BELOW = 5
#: ...and good when this many are strong.
GOOD_AT = 3
#: Search Console days (of the window) below which no list can be trusted.
MIN_COVERAGE_SHARE = 0.5


def reach_label(strong: int, found: int) -> str:
    if strong == 0 and found < THIN_BELOW:
        return "thin"
    return "good" if strong >= GOOD_AT else "some"


def advise(
    buckets: list[dict[str, Any]],
    focus_bucket_id: str | None,
    *,
    coverage_days: int,
    window_days: int,
) -> dict[str, Any]:
    """Say whether there is enough to work on, and where the movement is if there is not.

    It recommends; it never changes the focus. A thin bucket may be the right focus
    (a client priority that needs new pages), and the advice says that too.
    """
    if window_days and coverage_days < window_days * MIN_COVERAGE_SHARE:
        return {
            "level": "thin_data",
            "headline": "Not enough Search Console history to trust this list.",
            "reasons": [
                f"Search Console has {coverage_days} days of data in the {window_days}-day window. "
                "Positions and impressions from so few days can swing the ranking of every row."
            ],
            "suggestions": [{"kind": "data", "text": "Pull more Search Console history, then read the list again."}],
        }

    focus = next((b for b in buckets if b["id"] == focus_bucket_id), None)
    if focus is None:
        return {"level": "ok", "headline": "", "reasons": [], "suggestions": []}

    others = sorted(
        (b for b in buckets if b["id"] != focus["id"] and b["strong"] > 0),
        key=lambda b: b["expected_extra_clicks"],
        reverse=True,
    )
    if focus["reach"] != "thin":
        return {
            "level": "ok",
            "headline": f"{focus['name']} has enough to work with.",
            "reasons": [f"{focus['strong']} strong and {focus['possible']} possible searches are in reach."],
            "suggestions": [],
        }

    reasons = [
        f"{focus['found']} {'search' if focus['found'] == 1 else 'searches'} in reach, none strong, "
        f"for a possible +{focus['expected_extra_clicks']:g} clicks."
    ]
    if focus["unranked_terms"]:
        reasons.append(f"{focus['unranked_terms']} of its {focus['terms']} terms have no Google impressions at all.")
    reasons.append("No page ranks well enough to nudge, so moving this bucket means writing pages for it.")

    suggestions: list[dict[str, Any]] = [
        {
            "kind": "bucket",
            "bucket_id": b["id"],
            "name": b["name"],
            "text": f"{b['name']}: {b['strong']} strong, +{b['expected_extra_clicks']:g} extra clicks in the top 20.",
        }
        for b in others[:2]
    ]
    if others:
        headline = f"Shift Visibility to {others[0]['name']}, or treat {focus['name']} as a content job."
    else:
        headline = f"Nothing in any bucket is close enough to move. Treat {focus['name']} as a content job, or pick a different focus."
        suggestions.append({"kind": "focus", "text": "Visibility has little to move on any bucket; consider Traffic or Leads."})
    suggestions.append(
        {"kind": "content", "text": f"Keep {focus['name']} as the focus and plan new pages for its terms (Content hub, later)."}
    )
    return {"level": "shift", "headline": headline, "reasons": reasons, "suggestions": suggestions}


def bucket_overview(db: Session, client: Client, month: str, focus_bucket_id: str | None = None) -> dict[str, Any]:
    """Each bucket in one line, and advice on the focus: is there enough here to work on?"""
    buckets = (
        db.query(WatchlistBucket)
        .filter(WatchlistBucket.client_id == client.id)
        .order_by(WatchlistBucket.sort_order, WatchlistBucket.name)
        .all()
    )
    rows = []
    for bucket in buckets:
        result = build(db, client, month, bucket.id)
        terms = len(result["bucket"]["terms"]) if result["bucket"] else 0
        rows.append(
            {
                "id": str(bucket.id),
                "name": bucket.name,
                "terms": terms,
                # Brand searches are not something to move, so they do not count as in reach.
                "found": result["counts"]["found"] - result["counts"]["brand"],
                "strong": result["counts"]["strong"],
                "possible": result["counts"]["possible"] - result["counts"]["brand"],
                "expected_extra_clicks": round(sum(c["expected_extra_clicks"] for c in result["candidates"]), 1),
                "unranked_terms": len(result["unranked"]),
                "reach": reach_label(result["counts"]["strong"], result["counts"]["found"] - result["counts"]["brand"]),
            }
        )

    year, mon = int(month[:4]), int(month[5:7])
    start, end = windows(date(year, mon, 1))["current"]
    coverage = (
        db.query(func.count(func.distinct(FactGscDaily.date)))
        .filter(FactGscDaily.client_id == client.id, FactGscDaily.date >= start, FactGscDaily.date <= end)
        .scalar()
        or 0
    )
    window_days = (end - start).days + 1
    return {
        "buckets": rows,
        "coverage": {"days": int(coverage), "window_days": window_days},
        "advice": advise(rows, focus_bucket_id, coverage_days=int(coverage), window_days=window_days),
    }


_STOP = frozenset("a an and are as at be by for from how in is it of on or the to what when where which who why with your".split())


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[^\W_]+", text.lower()) if len(t) >= 2 and t not in _STOP]


def page_evidence(db: Session, client: Client, month: str, search: str, page: str) -> dict[str, Any]:
    """What else Search Console knows about a page and its search, for suggestions that need it.

    - `page_queries`: the searches this page gets impressions for, busiest first;
    - `competing_pages`: how many pages of the site show for the exact search;
    - `donors`: other pages that show for searches on the same topic, who could link here.
    """
    year, mon = int(month[:4]), int(month[5:7])
    start, end = windows(date(year, mon, 1))["current"]
    q = func.lower(func.trim(FactGscQueryPage.query))

    page_rows = (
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
        .order_by(func.sum(FactGscQueryPage.impressions).desc())
        .limit(80)
        .all()
    )
    page_queries = []
    for text, impressions, clicks, weighted in page_rows:
        impressions = float(impressions or 0)
        if impressions <= 0:
            continue
        page_queries.append(
            {
                "query": text,
                "impressions": round(impressions),
                "clicks": round(float(clicks or 0)),
                "position": round(float(weighted or 0) / impressions, 1),
            }
        )

    key = " ".join(search.lower().split())
    competing = (
        db.query(func.count(func.distinct(FactGscQueryPage.normalized_url)))
        .filter(
            FactGscQueryPage.client_id == client.id,
            q == key,
            FactGscQueryPage.date >= start,
            FactGscQueryPage.date <= end,
            FactGscQueryPage.impressions > 0,
        )
        .scalar()
        or 0
    )

    core = _tokens(search)
    donors: list[dict[str, Any]] = []
    # Topical, not identical: a page shows for the topic if it shares at least two of the search's
    # words (one if the search has only one). Numbers alone ("15") do not make a topic.
    meaningful = [t for t in core if not t.isdigit()]
    need = min(2, len(meaningful))
    if meaningful:
        topical = db.query(
            FactGscQueryPage.normalized_url,
            q.label("q"),
            func.sum(FactGscQueryPage.impressions).label("imp"),
        ).filter(
            FactGscQueryPage.client_id == client.id,
            FactGscQueryPage.normalized_url != page,
            FactGscQueryPage.date >= start,
            FactGscQueryPage.date <= end,
            or_(*[q.like(_like(t), escape="\\") for t in meaningful]),
        )
        best: dict[str, dict[str, Any]] = {}
        for url, text, imp in topical.group_by(FactGscQueryPage.normalized_url, "q").order_by(func.sum(FactGscQueryPage.impressions).desc()).limit(600).all():
            imp = float(imp or 0)
            if imp < 10 or len(set(_tokens(text)) & set(meaningful)) < need:
                continue
            if url not in best or imp > best[url]["impressions"]:
                best[url] = {"url": url, "query": text, "impressions": round(imp)}
        donors = sorted(best.values(), key=lambda d: d["impressions"], reverse=True)[:5]

    return {"page_queries": page_queries, "competing_pages": int(competing), "donors": donors}
