"""Terms worth watching instead: unwatched searches the site really shows for, with a reason to watch each.

The numbers choose the candidates: non-brand searches in Search Console or Bing over the last 90 days that are not on
the watchlist. A model then picks up to ten, writes one sentence on why, names the topic each belongs in, and may pair
one with a watched term that has shown nowhere in that time. The model only ever points at a row it was given, by its
number, so it cannot add a search or change a figure; a reason that quotes a figure it was not given is thrown away.
With no model to ask, the biggest candidates are kept with the reason the numbers give.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.decisions.content_gaps import content_words, is_noise_query
from app.decisions.visibility_candidates import brand_keys, is_brand
from app.llm_visibility import platforms
from app.models.bing_stats import FactBingQueryStat
from app.models.client import Client
from app.models.gsc import FactGscQueryPage
from app.models.watch_suggestion import WatchSuggestion
from app.models.watchlist import WatchlistBucket, WatchlistKeyword
from app.services.page_signals import is_navigational, rival_brand_term_groups
from app.services.review_visibility import _bing, _google, key_of
from app.services.search_visibility import _bing_all, gsc_keyword_suggestions, previous_range

WINDOW_DAYS = 90
MAX_SHOWN = 10
CANDIDATES_SENT = 30
#: Older than this, the list is rebuilt the next time the page is opened.
FRESH_DAYS = 30
#: A watched term this new is left alone: it has not had time to rank.
PROTECT_DAYS = 90
BING_MIN_IMPRESSIONS = 25
REASON_MAX = 200
PREFERRED = ("anthropic", "openai", "gemini")


def window(db: Session, client: Client) -> tuple[date, date]:
    """The 90 days ending where the client's search data ends."""
    google = db.query(func.max(FactGscQueryPage.date)).filter(FactGscQueryPage.client_id == client.id).scalar()
    bing = db.query(func.max(FactBingQueryStat.week_start)).filter(FactBingQueryStat.client_id == client.id).scalar()
    ends = [d for d in (google, bing + timedelta(days=6) if bing else None) if d]
    end = max(ends) if ends else date.today()
    return end - timedelta(days=WINDOW_DAYS - 1), end


def _engine(row: dict | None) -> dict[str, Any] | None:
    if not row or (row.get("impressions") or 0) <= 0:
        return None
    return {"impressions": round(row["impressions"]), "clicks": round(row.get("clicks") or 0), "position": row.get("position")}


def candidates(db: Session, client: Client, start: date, end: date, skip: set[str]) -> list[dict[str, Any]]:
    ps, pe = previous_range(start, end)
    bing = _bing_all(db, client, start, end)
    out: dict[str, dict[str, Any]] = {}
    for g in gsc_keyword_suggestions(db, client, start, end, ps, pe, limit=CANDIDATES_SENT * 2, strict=True):
        out[g["key"]] = {
            "query": g["query"], "key": g["key"], "page": g["page"], "note": g["relevance_note"],
            "google": {"impressions": g["impressions"], "clicks": g["clicks"], "position": g["position"]},
            "bing": _engine(bing.get(g["key"])),
        }
    watch_rows = db.query(WatchlistKeyword.keyword).filter(WatchlistKeyword.client_id == client.id).all()
    watched = {key_of(k) for (k,) in watch_rows}
    watch_words = content_words(" ".join(k for (k,) in watch_rows))
    b_keys = brand_keys(client)
    rivals, _ = rival_brand_term_groups(db, client)
    for k, v in bing.items():
        if k in out or k in watched or (v.get("impressions") or 0) < BING_MIN_IMPRESSIONS:
            continue
        if is_brand(k, b_keys) or is_noise_query(k, strict_platforms=True, allowed_words=watch_words) or is_navigational(k, rivals):
            continue
        out[k] = {"query": k, "key": k, "page": None, "note": "Showing in Bing, not in Search Console", "google": None, "bing": _engine(v)}

    def score(c: dict) -> float:
        return sum((e["impressions"] + 10 * e["clicks"]) for e in (c["google"], c["bing"]) if e)

    kept = [c for c in out.values() if c["key"] not in skip and c["key"] not in watched]
    return sorted(kept, key=lambda c: (-score(c), c["key"]))[:CANDIDATES_SENT]


def stale_watched(db: Session, client: Client, start: date, end: date) -> list[WatchlistKeyword]:
    """Watched terms with no impression in Google or Bing over the window, old enough to have had their chance."""
    has_google = db.query(FactGscQueryPage.id).filter(FactGscQueryPage.client_id == client.id, FactGscQueryPage.date >= start, FactGscQueryPage.date <= end).first()
    if has_google is None:
        return []  # with no Search Console data, every term would look dead
    cutoff = datetime.now(timezone.utc) - timedelta(days=PROTECT_DAYS)
    rows = db.query(WatchlistKeyword).filter(WatchlistKeyword.client_id == client.id, WatchlistKeyword.created_at <= cutoff).order_by(WatchlistKeyword.keyword).all()
    keys = [key_of(r.keyword) for r in rows]
    if not keys:
        return []
    google, bing = _google(db, client, keys, start, end), _bing(db, client, keys, start, end)
    return [r for r, k in zip(rows, keys) if not (google.get(k) or {}).get("impressions") and not (bing.get(k) or {}).get("impressions")]


def _numbers_line(c: dict) -> str:
    parts = []
    for name in ("google", "bing"):
        e = c[name]
        if e:
            pos = f", position {e['position']:g}" if e["position"] is not None else ""
            parts.append(f"{name.title()}: {e['impressions']} impressions, {e['clicks']} clicks{pos}")
    return "; ".join(parts)


def build_request(client: Client, cands: list[dict], buckets: dict[str, list[str]], stale: list[str]) -> str:
    watched = "\n".join(f"- {name}: {', '.join(terms) or 'no terms yet'}" for name, terms in buckets.items()) or "- nothing watched yet"
    listed = "\n".join(f'{i}. "{c["query"]}" ({_numbers_line(c)})' for i, c in enumerate(cands, 1))
    dead = "\n".join(f"- {t}" for t in stale) or "- none"
    return (
        f"You help an SEO consultant decide which search terms to watch for {client.client_name} ({client.domain}).\n\n"
        f"Terms watched now, by topic:\n{watched}\n\n"
        f"Real searches the site showed for in the last {WINDOW_DAYS} days that are NOT watched:\n{listed}\n\n"
        f"Watched terms that got no impressions in Google or Bing in that time:\n{dead}\n\n"
        f"Pick up to {MAX_SHOWN} of the numbered searches that are most worth watching. Prefer searches a buyer of what this "
        "business sells would type, and leave out ones that only reword a watched term or another pick.\n"
        'For each pick give: "n" (its number in the list), "reason" (one plain sentence, under 140 characters, on why it is '
        'worth watching; do not quote figures), "topic" (the exact name of one topic above, or null if none fits), and '
        '"replace" (the exact text of one no-impression watched term this search covers the same need as, or null; '
        "use each at most once and only when it is a close match).\n"
        'Answer with JSON only, exactly: {"picks": [{"n": 1, "reason": "...", "topic": "...", "replace": null}]}'
    )


def _parse(text: str) -> list[Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        picks = json.loads(cleaned[start : end + 1]).get("picks")
    except (json.JSONDecodeError, AttributeError):
        return []
    return picks if isinstance(picks, list) else []


def _given_figures(c: dict) -> set[str]:
    out = set(re.findall(r"\d+(?:\.\d+)?", c["query"]))
    for e in (c["google"], c["bing"]):
        if e:
            out |= {str(e["impressions"]), f"{e['impressions']:,}", str(e["clicks"])}
            if e["position"] is not None:
                out |= {f"{e['position']:g}", str(round(e["position"]))}
    return out | {str(WINDOW_DAYS)}


def keep(picks: list[Any], cands: list[dict], bucket_names: list[str], stale: list[str]) -> list[dict[str, Any]]:
    """Only picks that point at a real candidate; a topic or swap only when it is one that was offered."""
    by_bucket = {key_of(n): n for n in bucket_names}
    by_stale = {key_of(t): t for t in stale}
    seen: set[int] = set()
    used: set[str] = set()
    out: list[dict[str, Any]] = []
    for p in picks:
        n = p.get("n") if isinstance(p, dict) else None
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= len(cands) or n in seen:
            continue
        seen.add(n)
        c = cands[n - 1]
        reason = " ".join(str(p.get("reason") or "").split())[:REASON_MAX]
        written = bool(reason) and set(re.findall(r"\d[\d,]*(?:\.\d+)?", reason)) <= _given_figures(c)
        swap = by_stale.get(key_of(str(p.get("replace") or "")))
        if swap in used:
            swap = None
        if swap:
            used.add(swap)
        out.append({
            **c,
            "reason": reason if written else c["note"],
            "written_by": "ai" if written else "numbers",
            "bucket_name": by_bucket.get(key_of(str(p.get("topic") or ""))),
            "swap_keyword": swap,
        })
    return out[:MAX_SHOWN]


def by_numbers(cands: list[dict]) -> list[dict[str, Any]]:
    return [{**c, "reason": c["note"], "written_by": "numbers", "bucket_name": None, "swap_keyword": None} for c in cands[:MAX_SHOWN]]


def model_platform() -> str | None:
    return next((p for p in PREFERRED if platforms.api_key(p)), None)


def pick(db: Session, client: Client, cands: list[dict], stale: list[str]) -> list[dict[str, Any]]:
    platform = model_platform()
    if not cands or platform is None:
        return by_numbers(cands)
    buckets: dict[str, list[str]] = {}
    for name, kw in (
        db.query(WatchlistBucket.name, WatchlistKeyword.keyword)
        .outerjoin(WatchlistKeyword, WatchlistKeyword.bucket_id == WatchlistBucket.id)
        .filter(WatchlistBucket.client_id == client.id)
        .order_by(WatchlistBucket.sort_order, WatchlistKeyword.keyword)
    ):
        buckets.setdefault(name, [])
        if kw:
            buckets[name].append(kw)
    try:
        answer = platforms.write(platform, build_request(client, cands, buckets, stale))
    except platforms.PlatformError:
        return by_numbers(cands)
    return keep(_parse(answer.text), cands, list(buckets), stale) or by_numbers(cands)


def refresh(db: Session, client: Client) -> dict[str, Any]:
    """Rebuild the open suggestions. What was skipped stays skipped; what was decided is kept as a record."""
    start, end = window(db, client)
    rows = {r.term_key: r for r in db.query(WatchSuggestion).filter(WatchSuggestion.client_id == client.id)}
    skipped = {k for k, r in rows.items() if r.status == "skipped"}
    cands = candidates(db, client, start, end, skipped)
    picks = pick(db, client, cands, [r.keyword for r in stale_watched(db, client, start, end)])
    now = datetime.now(timezone.utc)
    chosen = {p["key"] for p in picks}
    for k, r in rows.items():
        if r.status == "open" and k not in chosen:
            db.delete(r)
        else:
            r.generated_at = now  # when the list was last built, whatever came of this row
    for p in picks:
        row = rows.get(p["key"])
        if row is None:
            row = WatchSuggestion(client_id=client.id, term_key=p["key"][:400])
            db.add(row)
        row.term, row.reason, row.written_by = p["query"][:400], p["reason"], p["written_by"]
        row.bucket_name, row.swap_keyword = p["bucket_name"], p["swap_keyword"]
        row.numbers = {"google": p["google"], "bing": p["bing"], "page": p["page"], "from": start.isoformat(), "to": end.isoformat()}
        row.status, row.generated_at, row.decided_at = "open", now, None
    db.commit()
    return listing(db, client)


def listing(db: Session, client: Client) -> dict[str, Any]:
    rows = db.query(WatchSuggestion).filter(WatchSuggestion.client_id == client.id).order_by(WatchSuggestion.generated_at.desc()).all()
    generated = max((r.generated_at for r in rows), default=None)
    watched = {key_of(k): (kid, k) for kid, k in db.query(WatchlistKeyword.id, WatchlistKeyword.keyword).filter(WatchlistKeyword.client_id == client.id)}

    def score(r: WatchSuggestion) -> float:
        return sum((e["impressions"] + 10 * e["clicks"]) for e in ((r.numbers or {}).get("google"), (r.numbers or {}).get("bing")) if e)

    shown = sorted((r for r in rows if r.status == "open" and r.term_key not in watched), key=lambda r: (-score(r), r.term_key))
    out = []
    for r in shown:
        swap = watched.get(key_of(r.swap_keyword)) if r.swap_keyword else None
        out.append({
            "id": str(r.id), "term": r.term, "reason": r.reason, "written_by": r.written_by, "topic": r.bucket_name,
            "swap": {"id": str(swap[0]), "term": swap[1]} if swap else None,
            "google": (r.numbers or {}).get("google"), "bing": (r.numbers or {}).get("bing"), "page": (r.numbers or {}).get("page"),
        })
    age = (datetime.now(timezone.utc) - generated) if generated else None
    return {
        "generated_at": generated.isoformat() if generated else None,
        "stale": age is None or age > timedelta(days=FRESH_DAYS),
        "ai_available": model_platform() is not None,
        "window_days": WINDOW_DAYS,
        "skipped": sum(1 for r in rows if r.status == "skipped"),
        "suggestions": out,
    }


def _bucket_for(db: Session, client: Client, row: WatchSuggestion, bucket_id: UUID | None, swapped: WatchlistKeyword | None) -> WatchlistBucket:
    q = db.query(WatchlistBucket).filter(WatchlistBucket.client_id == client.id)
    if bucket_id is not None:
        bucket = q.filter(WatchlistBucket.id == bucket_id).one_or_none()
        if bucket is None:
            raise LookupError("That topic is not on this client's watchlist.")
        return bucket
    bucket = q.filter(WatchlistBucket.name_key == key_of(row.bucket_name)).one_or_none() if row.bucket_name else None
    if bucket is None and swapped is not None:
        bucket = db.get(WatchlistBucket, swapped.bucket_id)
    bucket = bucket or q.order_by(WatchlistBucket.sort_order, WatchlistBucket.name).first()
    if bucket is None:
        bucket = WatchlistBucket(client_id=client.id, name="General", name_key="general", sort_order=0)
        db.add(bucket)
        db.flush()
    return bucket


def decide(db: Session, client: Client, suggestion_id: UUID, action: str, bucket_id: UUID | None = None) -> dict[str, Any]:
    """Add the term, add it in place of the watched term it was paired with, or skip it for good."""
    row = db.query(WatchSuggestion).filter(WatchSuggestion.id == suggestion_id, WatchSuggestion.client_id == client.id, WatchSuggestion.status == "open").one_or_none()
    if row is None:
        raise LookupError("That suggestion is no longer open.")
    if action == "skip":
        row.status = "skipped"
    else:
        swapped = None
        if action == "swap":
            swapped = (
                db.query(WatchlistKeyword).filter(WatchlistKeyword.client_id == client.id, WatchlistKeyword.keyword_key == key_of(row.swap_keyword or "")).one_or_none()
                if row.swap_keyword else None
            )
            if swapped is None:
                raise ValueError("The term this would replace is no longer on the watchlist. Add it instead.")
        bucket = _bucket_for(db, client, row, bucket_id, swapped)
        exists = db.query(WatchlistKeyword.id).filter(WatchlistKeyword.client_id == client.id, WatchlistKeyword.keyword_key == row.term_key).first()
        if exists is None:
            db.add(WatchlistKeyword(client_id=client.id, bucket_id=bucket.id, keyword=row.term, keyword_key=row.term_key, source="suggested"))
        if swapped is not None:
            # Search Console and Bing keep the old term's history by its text, so nothing measured is lost.
            db.delete(swapped)
        row.status = "swapped" if swapped is not None else "added"
    row.decided_at = datetime.now(timezone.utc)
    db.commit()
    return listing(db, client)
