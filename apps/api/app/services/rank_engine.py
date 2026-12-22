"""One search engine per client for rank readings.

SE Ranking tracks a project on one or more engines (Google desktop, Google mobile, Bing, another country...) and
stores every ranking, keyword and competitor row per engine (`site_engine_id`). Grouping those rows by keyword alone
lets one engine's reading overwrite another's and counts a keyword once per engine. Every reading that groups by
keyword therefore uses the client's primary engine: a Google engine that is not mobile, the one tracking the most
keywords. Which engine that is goes on the screen beside the numbers.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, true
from sqlalchemy.orm import Session

from app.models.seranking import FactSerRanking, SerSiteEngine


def _is_google_desktop(name: str | None) -> bool:
    text = (name or "").lower()
    return "google" in text and "mobile" not in text


def _sort_id(value: str) -> tuple[int, Any]:
    return (0, int(value)) if value.isdigit() else (1, value)


def primary_engine(db: Session, client_id: UUID) -> str | None:
    """The `site_engine_id` rank readings use, or None when the client has no rankings and no engines on file."""
    engines = db.query(SerSiteEngine).filter(SerSiteEngine.client_id == client_id).all()
    if engines:
        preferred = [e for e in engines if _is_google_desktop(e.name)] or engines
        preferred.sort(key=lambda e: (-(e.keyword_count or 0), _sort_id(e.site_engine_id)))
        return preferred[0].site_engine_id
    # No engine names yet (synced before they were kept): the engine with the most readings on the newest day.
    latest = db.query(func.max(FactSerRanking.date)).filter(FactSerRanking.client_id == client_id).scalar()
    if latest is None:
        return None
    counts = (
        db.query(FactSerRanking.site_engine_id, func.count())
        .filter(FactSerRanking.client_id == client_id, FactSerRanking.date == latest)
        .group_by(FactSerRanking.site_engine_id)
        .all()
    )
    counts.sort(key=lambda row: (-row[1], _sort_id(row[0] or "")))
    return counts[0][0] if counts else None


def on_primary(db: Session, client_id: UUID, column) -> Any:
    """A filter clause keeping rows from the client's primary engine (everything when it has none)."""
    engine = primary_engine(db, client_id)
    return true() if engine is None else column == engine


def describe(db: Session, client_id: UUID) -> dict[str, Any] | None:
    """`{site_engine_id, name}` of the primary engine, for the screen to say which engine the ranks come from."""
    engine = primary_engine(db, client_id)
    if engine is None:
        return None
    row = db.query(SerSiteEngine).filter(SerSiteEngine.client_id == client_id, SerSiteEngine.site_engine_id == engine).one_or_none()
    others = db.query(func.count(SerSiteEngine.id)).filter(SerSiteEngine.client_id == client_id, SerSiteEngine.site_engine_id != engine).scalar() or 0
    return {"site_engine_id": engine, "name": (row.name if row and row.name else None), "other_engines": int(others)}


#: SE Ranking stores "not ranking" as 0 (or leaves it empty) and as 101 ("beyond the top 100").
TOP_POSITION = 100


def ranked(position: Any) -> float | None:
    """A tracked position as a number when the keyword ranks (1-100), else None: 0, missing and >100 mean not ranking."""
    if position is None:
        return None
    value = float(position)
    return value if 0 < value <= TOP_POSITION else None
