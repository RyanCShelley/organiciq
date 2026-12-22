"""The client's own search visibility, on the same footing as its competitors'.

SE Ranking's competitor metrics list every domain in the top 10 for the project's tracked keywords, per engine and
date. The sync reads the client's own domain from that same list (facts_ser_own_visibility), so the client and its
competitors are scored by one formula, on one scale, on one engine. Every "you vs competitors" reading, and the
site visibility headline that sits beside it, uses this score on the client's primary engine (rank_engine).

The project summary (facts_ser_site_summary) is a different calculation with no engine; comparing it with competitor
rows understated or overstated the client. When no own score has been recorded yet, readings return None and the
screen says it is not known yet rather than falling back to the summary.

Scale: the value is stored exactly as SE Ranking returns it for competitors (a percentage, 0-100), so self and
competitor numbers compare directly.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.seranking import FactSerCompetitor, FactSerOwnVisibility
from app.services.rank_engine import on_primary


def latest(db: Session, client_id: UUID, start: date | None, end: date) -> float | None:
    """The newest own score on the primary engine dated in [start, end] (no lower bound when start is None)."""
    query = db.query(FactSerOwnVisibility.visibility).filter(
        FactSerOwnVisibility.client_id == client_id,
        on_primary(db, client_id, FactSerOwnVisibility.site_engine_id),
        FactSerOwnVisibility.metric_date <= end,
    )
    if start is not None:
        query = query.filter(FactSerOwnVisibility.metric_date >= start)
    row = query.order_by(FactSerOwnVisibility.metric_date.desc()).first()
    return float(row[0]) if row else None


def nearest(db: Session, client_id: UUID, when: date, tolerance_days: int) -> float | None:
    """The own score dated nearest `when`, within the tolerance, for a trend that needs a 'before'."""
    row = (
        db.query(FactSerOwnVisibility.visibility)
        .filter(
            FactSerOwnVisibility.client_id == client_id,
            on_primary(db, client_id, FactSerOwnVisibility.site_engine_id),
            FactSerOwnVisibility.metric_date >= when - timedelta(days=tolerance_days),
            FactSerOwnVisibility.metric_date <= when + timedelta(days=tolerance_days),
        )
        .order_by(func.abs(FactSerOwnVisibility.metric_date - when))
        .first()
    )
    return float(row[0]) if row else None


def by_date(db: Session, client_id: UUID, start: date, end: date) -> dict[date, float]:
    """Each day's own score on the primary engine in [start, end], for a sparkline on the same source as the value."""
    rows = (
        db.query(FactSerOwnVisibility.metric_date, FactSerOwnVisibility.visibility)
        .filter(
            FactSerOwnVisibility.client_id == client_id,
            on_primary(db, client_id, FactSerOwnVisibility.site_engine_id),
            FactSerOwnVisibility.metric_date >= start,
            FactSerOwnVisibility.metric_date <= end,
        )
        .all()
    )
    return {day: float(value) for day, value in rows}


def competitors(db: Session, client_id: UUID, start: date | None, end: date) -> dict[str, dict]:
    """Each competitor's newest visibility on the primary engine dated in [start, end]: `{competitor_id: {name, visibility}}`."""
    query = db.query(FactSerCompetitor).filter(
        FactSerCompetitor.client_id == client_id,
        on_primary(db, client_id, FactSerCompetitor.site_engine_id),
        FactSerCompetitor.metric_date.isnot(None),
        FactSerCompetitor.metric_date <= end,
        FactSerCompetitor.visibility.isnot(None),
    )
    if start is not None:
        query = query.filter(FactSerCompetitor.metric_date >= start)
    out: dict[str, dict] = {}
    for row in query.order_by(FactSerCompetitor.metric_date.desc(), FactSerCompetitor.updated_at.desc()):
        out.setdefault(row.competitor_id, {"name": row.name or row.url or row.competitor_id, "visibility": float(row.visibility)})
    return out


def share(db: Session, client_id: UUID, start: date, end: date) -> float | None:
    """The client's share (%) of the visibility held by it and its tracked competitors, all from one payload and engine.

    None when the client's own score or any competitor score is missing: a share against nothing says nothing.
    """
    ours = latest(db, client_id, start, end)
    if ours is None:
        return None
    rivals = sum(c["visibility"] for c in competitors(db, client_id, start, end).values())
    if rivals <= 0:
        return None
    total = ours + rivals
    return (ours / total) * 100 if total > 0 else None
