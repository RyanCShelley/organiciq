"""THE lead rate: visits with at least one lead ÷ visits, from stored GA4 rows.

Every lead rate in the app (dashboard, baseline, goals, focus lists, results, annotations,
business intelligence) reads it through here, so they cannot disagree. The numerator is
`facts_ga4_traffic.lead_sessions`, which the GA4 sync measures with the one lead definition
(lead_conversions.counted_events); see ingestion/ga4/fetch.py.

- A visit with two form fills is one visit with a lead. Lead *counts* (leads) stay event counts.
- Test-lead rules on url, source or dates zero the visits with a lead on the rows they cover.
  A rule naming only an event is removed before GA4 is asked. A rule combining an event with
  other conditions can't be told apart in a sessions report, so its other conditions decide.
- Rows pulled before the column existed are NULL: "not measured", never a zero rate. A range
  with any such row has no rate until GA4 history is re-pulled.
- While the lead events change and GA4 history is re-pulled to match (services/lead_remeasure),
  every rate reads "remeasuring": the stored rows were measured with the old events.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.models.config import LeadExclusion
from app.models.ga4 import FactGa4Traffic

NOT_MEASURED = "Visits with a lead haven't been measured for this period yet; re-pull GA4 history to fill them in."
REMEASURING = (
    "Lead rate is being remeasured with the new lead events; it will be back when the GA4 re-pull finishes."
)


def remeasuring(db: Session, client_id: UUID) -> bool:
    from app.services import lead_remeasure

    return lead_remeasure.in_progress(db, client_id)


def unavailable_reason(db: Session, client_id: UUID) -> str:
    """Why a rate is missing: being remeasured, or never measured."""
    return REMEASURING if remeasuring(db, client_id) else NOT_MEASURED


def _rule_clause(rule: LeadExclusion):
    if rule.event_name and not (rule.url_pattern or rule.session_source or rule.date_from or rule.date_to):
        return None  # applied before GA4 is asked
    parts = []
    if rule.url_pattern:
        pattern = rule.url_pattern.strip()
        if pattern.endswith("*"):
            parts.append(FactGa4Traffic.normalized_url.startswith(pattern[:-1], autoescape=True))
        else:
            parts.append(FactGa4Traffic.normalized_url == pattern)
    if rule.session_source:
        parts.append(FactGa4Traffic.session_source == rule.session_source)
    if rule.date_from:
        parts.append(FactGa4Traffic.date >= rule.date_from)
    if rule.date_to:
        parts.append(FactGa4Traffic.date <= rule.date_to)
    return and_(*parts) if parts else None


def excluded_clause(db: Session, client_id: UUID):
    clauses = [c for c in (_rule_clause(r) for r in db.query(LeadExclusion).filter(LeadExclusion.client_id == client_id)) if c is not None]
    return or_(*clauses) if clauses else None


def columns(db: Session, client_id: UUID) -> tuple[Any, Any, Any]:
    """(sessions, visits with a lead, rows not measured) aggregates for a FactGa4Traffic query."""
    excluded = excluded_clause(db, client_id)
    lead = FactGa4Traffic.lead_sessions if excluded is None else case((excluded, 0), else_=FactGa4Traffic.lead_sessions)
    return (
        func.coalesce(func.sum(FactGa4Traffic.sessions), 0),
        func.coalesce(func.sum(lead), 0),
        func.count().filter(FactGa4Traffic.lead_sessions.is_(None)),
    )


@dataclass(frozen=True)
class LeadRate:
    sessions: float
    lead_sessions: float | None  # None when not measured
    measured: bool
    remeasuring: bool = False  # the lead events changed and GA4 history is being re-pulled

    @property
    def status(self) -> str:
        return "measured" if self.measured else "remeasuring" if self.remeasuring else "not_measured"

    @property
    def reason(self) -> str | None:
        return None if self.measured else REMEASURING if self.remeasuring else NOT_MEASURED

    @property
    def rate_pct(self) -> float | None:
        if not self.measured or self.lead_sessions is None or self.sessions <= 0:
            return None
        return self.lead_sessions / self.sessions * 100.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "lead_sessions": self.lead_sessions,
            "lead_rate_pct": self.rate_pct,
            "lead_rate_status": self.status,
            "lead_rate_reason": self.reason,
        }


def from_row(sessions: Any, lead_sessions: Any, unmeasured: Any, *, held: bool = False) -> LeadRate:
    """`held`: the client is being remeasured, so no stored rate is shown."""
    s = float(sessions or 0)
    if held:
        return LeadRate(sessions=s, lead_sessions=None, measured=False, remeasuring=True)
    measured = int(unmeasured or 0) == 0 and s > 0
    return LeadRate(sessions=s, lead_sessions=float(lead_sessions or 0) if measured else None, measured=measured)


def measure(
    db: Session,
    client_id: UUID,
    start: date,
    end: date,
    *,
    channel: Any | None = None,
    url: str | None = None,
    urls: list[str] | None = None,
) -> LeadRate:
    """The lead rate over a period: all channels unless one is named, the whole site unless pages are."""
    q = db.query(*columns(db, client_id)).filter(
        FactGa4Traffic.client_id == client_id, FactGa4Traffic.date >= start, FactGa4Traffic.date <= end
    )
    if channel is not None:
        q = q.filter(FactGa4Traffic.channel == channel)
    if url is not None:
        q = q.filter(FactGa4Traffic.normalized_url == url)
    if urls is not None:
        q = q.filter(FactGa4Traffic.normalized_url.in_(urls))
    return from_row(*q.one(), held=remeasuring(db, client_id))


def grouped(
    db: Session,
    client_id: UUID,
    start: date,
    end: date,
    key: Any,
    *,
    channel: Any | None = None,
) -> dict[Any, LeadRate]:
    """The lead rate per group (a page, a month, a channel, a day): `key` is the column or expression to group by."""
    q = db.query(key, *columns(db, client_id)).filter(
        FactGa4Traffic.client_id == client_id, FactGa4Traffic.date >= start, FactGa4Traffic.date <= end
    )
    if channel is not None:
        q = q.filter(FactGa4Traffic.channel == channel)
    held = remeasuring(db, client_id)
    return {k: from_row(s, ls, un, held=held) for k, s, ls, un in q.group_by(key).all()}


def rate_pct(lead_sessions: float | None, sessions: float | None) -> float | None:
    if lead_sessions is None or not sessions:
        return None
    return lead_sessions / sessions * 100.0
