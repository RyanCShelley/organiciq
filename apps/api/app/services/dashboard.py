"""Dashboard KPIs from validated facts only — no invented metrics."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.services.lead_exclusions import not_excluded
from app.models.client import Client
from app.models.config import OrganicChannel
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.gsc import FactGscDaily, FactGscPage
from app.models.job import DataWatermark, ValidationStatus
from app.services.lead_goals import bing_search_totals, current_lead_goal, current_pillar_goals, schedule_payload
from app.models.seranking import (
    FactSerKeyword,
    FactSerRanking,
)
from app.services.rank_engine import describe as describe_engine, on_primary, ranked

CHANNEL_LABELS: dict[OrganicChannel, str] = {
    OrganicChannel.ORGANIC_SEARCH: "Organic Search",
    OrganicChannel.AI_REFERRAL: "AI Referral",
    OrganicChannel.DIRECT_UNATTRIBUTED: "Direct / Unattributed",
    OrganicChannel.PAID_SEARCH: "Paid Search",
    OrganicChannel.PAID_SOCIAL: "Paid Social",
    OrganicChannel.DISPLAY: "Display",
    OrganicChannel.CROSS_NETWORK: "Cross-network",
    OrganicChannel.OTHER_PAID: "Other Paid",
    OrganicChannel.REFERRAL: "Referral",
    OrganicChannel.SOCIAL: "Social",
    OrganicChannel.EMAIL: "Email",
    OrganicChannel.OTHER: "Other",
}

DASHBOARD_WATERMARK_SOURCES = (
    "ga4",
    "gsc_pages",
    "gsc_queries",
    "se_ranking_search",
)


def previous_period(from_date: date, to_date: date) -> tuple[date, date]:
    days = (to_date - from_date).days + 1
    prev_end = from_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    return prev_start, prev_end


DAYS_PER_MONTH = 30


def period_lead_goal(monthly_goal: int | None, from_date: date, to_date: date) -> tuple[int | None, int]:
    """Scale a configured monthly lead goal to the selected dashboard window."""
    period_days = (to_date - from_date).days + 1
    if monthly_goal is None or monthly_goal <= 0:
        return None, period_days
    scaled = round(monthly_goal * period_days / DAYS_PER_MONTH)
    if scaled <= 0:
        scaled = 1
    return scaled, period_days


def _to_float(value: Decimal | int | float | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _period_metric(
    current: float | int | None,
    previous: float | int | None,
    series: list[float] | None = None,
) -> dict[str, Any]:
    change_pct: float | None = None
    if current is not None and previous is not None and previous != 0:
        change_pct = ((current - previous) / previous) * 100
    payload: dict[str, Any] = {
        "current": _to_float(current),
        "previous": _to_float(previous),
        "change_pct": change_pct,
        "series": series or [],
    }
    return payload


def _date_axis(period: tuple[date, date] | None) -> list[date]:
    if period is None:
        return []
    start, end = period
    days = (end - start).days + 1
    if days <= 0:
        return []
    return [start + timedelta(days=i) for i in range(days)]


def _fill_daily(
    period: tuple[date, date] | None,
    by_date: dict[date, float],
    *,
    default: float = 0.0,
    forward_fill: bool = False,
) -> list[float]:
    axis = _date_axis(period)
    if not axis:
        return []
    out: list[float] = []
    last: float | None = None
    for day in axis:
        if day in by_date:
            last = float(by_date[day])
            out.append(last)
        elif forward_fill and last is not None:
            out.append(last)
        else:
            out.append(default)
    return out


def _baseline_rate_is_lead_rate(client: Client) -> bool:
    """Baselines locked before method v2 stored leads per 100 visits as their "lead rate". Comparing that with
    today's lead rate (visits with a lead ÷ visits) would compare two different numbers, so it is left out until
    the baseline is relocked."""
    from sqlalchemy.orm import object_session

    from app.models.baseline import BaselineVersion

    db = object_session(client)
    if db is None or client.baseline_lead_rate_pct is None:
        return False
    method = (
        db.query(BaselineVersion.method_version)
        .filter(BaselineVersion.client_id == client.id)
        .order_by(BaselineVersion.version.desc())
        .limit(1)
        .scalar()
    )
    return bool(method) and method >= "baseline-2026-12"


def _baseline_comparison(
    client: Client,
    *,
    current_sessions: float | None,
    current_leads: int | None,
    current_lead_rate: float | None,
    current_window: tuple[date, date] | None,
    sessions_series: list[float] | None = None,
    leads_series: list[float] | None = None,
    lead_rate_series: list[float] | None = None,
    monthly_actuals: list[dict[str, Any]] | None = None,
    cumulative: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare the selected window (scaled to monthly) against the frozen baseline snapshot."""
    has_baseline = (
        client.baseline_monthly_sessions is not None or client.baseline_monthly_leads is not None
    )
    period_days = 0
    window_payload: dict[str, Any] | None = None
    if current_window is not None:
        window_from, window_to = current_window
        period_days = (window_to - window_from).days + 1
        window_payload = {
            "from": window_from.isoformat(),
            "to": window_to.isoformat(),
            "days": period_days,
        }

    monthly_sessions = (
        (current_sessions * DAYS_PER_MONTH / period_days)
        if current_sessions is not None and period_days > 0
        else None
    )
    monthly_leads = (
        (current_leads * DAYS_PER_MONTH / period_days)
        if current_leads is not None and period_days > 0
        else None
    )

    # The locked baseline's lead rate (visits with a lead ÷ visits). Leads ÷ visits is a different number
    # (repeats count), so it is never used to stand in for a missing one.
    baseline_rate = _to_float(client.baseline_lead_rate_pct) if _baseline_rate_is_lead_rate(client) else None

    tier_name = client.tier.tier_name if getattr(client, "tier", None) is not None else None

    return {
        "configured": has_baseline,
        "as_of": client.baseline_as_of.isoformat() if client.baseline_as_of else None,
        # The window the snapshot was measured over — distinct from
        # current_window, which is the period being viewed.
        "period_start": (
            client.baseline_period_start.isoformat() if client.baseline_period_start else None
        ),
        "period_end": (
            client.baseline_period_end.isoformat()
            if client.baseline_period_end
            else (client.baseline_as_of.isoformat() if client.baseline_as_of else None)
        ),
        "source": client.baseline_source,
        "notes": client.baseline_notes,
        "tier_name": tier_name,
        # Frozen benchmarks, so the dashboard can show progress against them.
        "projection": client.baseline_projection_json,
        "current_window": window_payload,
        # Monthly lead history behind the projection curve.
        "monthly_actuals": monthly_actuals or [],
        # Running totals of sessions and leads over the viewing window and the
        # period before it, for the pacing charts.
        "cumulative": cumulative or {"window_days": 0, "current": [], "previous": []},
        "monthly_sessions": client.baseline_monthly_sessions,
        "monthly_leads": client.baseline_monthly_leads,
        "lead_rate": baseline_rate,
        "vs_current": {
            "sessions": _period_metric(
                monthly_sessions, client.baseline_monthly_sessions, sessions_series
            ),
            "leads": _period_metric(monthly_leads, client.baseline_monthly_leads, leads_series),
            "lead_rate": _period_metric(current_lead_rate, baseline_rate, lead_rate_series),
        },
    }


def _monthly_lead_actuals(
    db: Session,
    client_id: UUID,
    event_names: list[str],
    *,
    since: date | None,
) -> list[dict[str, Any]]:
    """
    Recorded lead events per calendar month, for the progress chart.

    The chart plots months, but every other series on the dashboard is scoped to
    the viewing window, so this is read separately and spans the whole history
    from the baseline forward.

    The month in progress is included and flagged `partial`: hiding it loses the
    most recent data, and plotting it unmarked reads as a collapse that is an
    artifact of the calendar rather than of performance.
    """
    if not event_names:
        return []

    month = func.date_trunc("month", FactGa4Event.date)
    query = (
        db.query(month.label("month"), func.coalesce(func.sum(FactGa4Event.event_count), 0))
        .filter(
            FactGa4Event.client_id == client_id,
            FactGa4Event.event_name.in_(event_names),
            not_excluded(db, client_id),
        )
        .group_by(month)
        .order_by(month)
    )
    if since is not None:
        query = query.filter(FactGa4Event.date >= since.replace(day=1))

    today = date.today()
    current_month = today.replace(day=1)
    rows: list[dict[str, Any]] = []
    for value, leads in query.all():
        start = value.date() if hasattr(value, "date") else value
        rows.append(
            {
                "month": start.isoformat()[:7],
                "leads": int(leads or 0),
                "partial": start >= current_month,
            }
        )
    return rows


def _cumulative_series(
    db: Session,
    client_id: UUID,
    event_names: list[str],
    period: tuple[date, date] | None,
) -> list[dict[str, Any]]:
    """
    Running totals of sessions and leads for each day in `period`.

    The card asks whether we are counting toward the goal, so the series
    accumulates from the first day of the window rather than rolling: the last
    point is the period's total, and the slope is the rate we are adding at.

    Days with no rows add nothing, which is right for a running total — a quiet
    day flattens the line instead of breaking it.
    """
    if period is None:
        return []
    start, end = period
    if start > end:
        return []

    session_rows = (
        db.query(FactGa4Traffic.date, func.coalesce(func.sum(FactGa4Traffic.sessions), 0))
        .filter(
            FactGa4Traffic.client_id == client_id,
            FactGa4Traffic.date >= start,
            FactGa4Traffic.date <= end,
        )
        .group_by(FactGa4Traffic.date)
        .all()
    )
    sessions_by_day = {day: float(value or 0) for day, value in session_rows}

    leads_by_day: dict[date, float] = {}
    if event_names:
        lead_rows = (
            db.query(FactGa4Event.date, func.coalesce(func.sum(FactGa4Event.event_count), 0))
            .filter(
                FactGa4Event.client_id == client_id,
                FactGa4Event.date >= start,
                FactGa4Event.date <= end,
                FactGa4Event.event_name.in_(event_names),
                not_excluded(db, client_id),
            )
            .group_by(FactGa4Event.date)
            .all()
        )
        leads_by_day = {day: float(value or 0) for day, value in lead_rows}

    if not sessions_by_day and not leads_by_day:
        return []

    out: list[dict[str, Any]] = []
    sessions_total = leads_total = 0.0
    day = start
    while day <= end:
        sessions_total += sessions_by_day.get(day, 0.0)
        leads_total += leads_by_day.get(day, 0.0)
        out.append(
            {
                "date": day.isoformat(),
                "sessions": round(sessions_total, 2),
                "leads": round(leads_total, 2),
            }
        )
        day += timedelta(days=1)
    return out


def _load_watermarks(db: Session, client_id: UUID) -> dict[str, DataWatermark]:
    rows = db.query(DataWatermark).filter(DataWatermark.client_id == client_id).all()
    return {row.source: row for row in rows}


def _effective_range(
    from_date: date,
    to_date: date,
    watermark: DataWatermark | None,
) -> tuple[date, date] | None:
    if watermark is None or watermark.fact_through_date is None:
        return None
    if watermark.validation_status != ValidationStatus.PASSED:
        return None
    effective_to = min(to_date, watermark.fact_through_date)
    if effective_to < from_date:
        return None
    return from_date, effective_to


def _comparison_range(from_date, to_date, current, watermark):
    """Compare the observed prefix with the same days of the requested prior window.

    For Oct 1–17 observed through Oct 14, compare Sep 14–27, not all
    Sep 14–30. If the prior window is itself incomplete, withhold its delta.
    """
    if current is None:
        return None
    prior_start, _ = previous_period(from_date, to_date)
    prior_end = prior_start + (current[1] - current[0])
    prior = _effective_range(prior_start, prior_end, watermark)
    return prior if prior == (prior_start, prior_end) else None


def _freshness(watermarks: dict[str, DataWatermark]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source in DASHBOARD_WATERMARK_SOURCES:
        watermark = watermarks.get(source)
        rows.append(
            {
                "source": source,
                "fact_through": watermark.fact_through_date.isoformat()
                if watermark and watermark.fact_through_date
                else None,
                "validation": watermark.validation_status.value
                if watermark and watermark.validation_status
                else None,
                "available": watermark is not None
                and watermark.validation_status == ValidationStatus.PASSED
                and watermark.fact_through_date is not None,
            }
        )
    return rows


def _lead_event_names(db: Session, client_id: UUID) -> list[str]:
    from app.services.lead_conversions import counted_events

    return counted_events(db, client_id)


def _sum_leads(
    db: Session,
    client_id: UUID,
    event_names: list[str],
    period: tuple[date, date] | None,
) -> int | None:
    if not event_names or period is None:
        return None
    start, end = period
    total = (
        db.query(func.coalesce(func.sum(FactGa4Event.event_count), 0))
        .filter(
            FactGa4Event.client_id == client_id,
            FactGa4Event.date >= start,
            FactGa4Event.date <= end,
            FactGa4Event.event_name.in_(event_names),
            not_excluded(db, client_id),
        )
        .scalar()
    )
    return int(total or 0)


def _sum_sessions(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> float | None:
    if period is None:
        return None
    start, end = period
    total = (
        db.query(func.coalesce(func.sum(FactGa4Traffic.sessions), 0))
        .filter(
            FactGa4Traffic.client_id == client_id,
            FactGa4Traffic.date >= start,
            FactGa4Traffic.date <= end,
        )
        .scalar()
    )
    return float(total or 0)


def _daily_ga4_traffic_series(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> tuple[list[float], list[float]]:
    """Return (sessions_series, views_series) for each day in period."""
    if period is None:
        return [], []
    start, end = period
    rows = (
        db.query(
            FactGa4Traffic.date,
            func.coalesce(func.sum(FactGa4Traffic.sessions), 0),
            func.coalesce(func.sum(FactGa4Traffic.views), 0),
        )
        .filter(
            FactGa4Traffic.client_id == client_id,
            FactGa4Traffic.date >= start,
            FactGa4Traffic.date <= end,
        )
        .group_by(FactGa4Traffic.date)
        .all()
    )
    sessions_by_date = {day: float(sessions or 0) for day, sessions, _ in rows}
    views_by_date = {day: float(views or 0) for day, _, views in rows}
    return (
        _fill_daily(period, sessions_by_date),
        _fill_daily(period, views_by_date),
    )


def _daily_leads_series(
    db: Session,
    client_id: UUID,
    event_names: list[str],
    period: tuple[date, date] | None,
) -> list[float]:
    if not event_names or period is None:
        return []
    start, end = period
    rows = (
        db.query(
            FactGa4Event.date,
            func.coalesce(func.sum(FactGa4Event.event_count), 0),
        )
        .filter(
            FactGa4Event.client_id == client_id,
            FactGa4Event.date >= start,
            FactGa4Event.date <= end,
            FactGa4Event.event_name.in_(event_names),
            not_excluded(db, client_id),
        )
        .group_by(FactGa4Event.date)
        .all()
    )
    by_date = {day: float(total or 0) for day, total in rows}
    return _fill_daily(period, by_date)


def _daily_lead_rate_series(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> list[float]:
    """Visits with a lead ÷ visits, per day. Empty when any day in the period isn't measured yet."""
    if period is None:
        return []
    from app.services import lead_rate

    by_day = lead_rate.grouped(db, client_id, period[0], period[1], FactGa4Traffic.date)
    if any(not r.measured for r in by_day.values() if r.sessions > 0):
        return []
    return _fill_daily(period, {day: r.rate_pct or 0.0 for day, r in by_day.items()})


def _daily_gsc_series(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Return (impressions, clicks, ctr_pct, avg_position) daily series."""
    if period is None:
        return [], [], [], []
    start, end = period
    daily_count = (
        db.query(func.count())
        .select_from(FactGscDaily)
        .filter(
            FactGscDaily.client_id == client_id,
            FactGscDaily.date >= start,
            FactGscDaily.date <= end,
        )
        .scalar()
    )
    fact_model = FactGscDaily if daily_count else FactGscPage
    rows = (
        db.query(
            fact_model.date,
            func.coalesce(func.sum(fact_model.impressions), 0),
            func.coalesce(func.sum(fact_model.clicks), 0),
            func.coalesce(func.sum(fact_model.average_position * fact_model.impressions), 0),
        )
        .filter(
            fact_model.client_id == client_id,
            fact_model.date >= start,
            fact_model.date <= end,
        )
        .group_by(fact_model.date)
        .all()
    )
    impressions_by: dict[date, float] = {}
    clicks_by: dict[date, float] = {}
    ctr_by: dict[date, float] = {}
    pos_by: dict[date, float] = {}
    for day, impressions, clicks, weighted_pos in rows:
        impr = float(impressions or 0)
        clk = float(clicks or 0)
        wpos = float(weighted_pos or 0)
        impressions_by[day] = impr
        clicks_by[day] = clk
        ctr_by[day] = (clk / impr) * 100 if impr > 0 else 0.0
        if impr > 0:
            pos_by[day] = wpos / impr
    return (
        _fill_daily(period, impressions_by),
        _fill_daily(period, clicks_by),
        _fill_daily(period, ctr_by),
        _fill_daily(period, pos_by, forward_fill=True),
    )


def _daily_ai_presence_series(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> dict[str, list[float]]:
    """AI presence by day from the LLM tracker's runs. The tracker runs now and then, not daily, so the chart shows only a fully observed period."""
    empty = {"mention_presence": [], "link_presence": [], "mention_top3": [], "link_top3": []}
    if period is None:
        return empty
    from app.llm_visibility import readings

    start, end = period
    found = readings.daily_presence(db, client_id, start, end)
    days = (end - start).days + 1
    mention = {d: v["mention_pct"] for d, v in found.items()}
    link = {d: v["cited_pct"] for d, v in found.items()}
    return {
        "mention_presence": _fill_daily(period, mention) if len(mention) == days else [],
        "link_presence": _fill_daily(period, link) if len(link) == days else [],
        "mention_top3": [],
        "link_top3": [],
    }


def _daily_site_visibility_series(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> list[float]:
    """The client's own visibility each day (own_visibility), the same source as the site visibility value."""
    if period is None:
        return []
    from app.services import own_visibility

    by_date = own_visibility.by_date(db, client_id, *period)
    return _fill_daily(period, by_date, forward_fill=True) if by_date else []


def _channel_models(db, client_id, period):
    from app.models.ga4 import Ga4NativeChannelObservation
    from app.services.service_reporting import has_native_coverage
    client = db.get(Client, client_id)
    if client and client.service_reporting is not None and has_native_coverage(db, client_id, period):
        return Ga4NativeChannelObservation, Ga4NativeChannelObservation, [Ga4NativeChannelObservation.event_name == ""]
    return FactGa4Traffic, FactGa4Event, []


def _leads_by_channel(
    db: Session,
    client_id: UUID,
    event_names: list[str],
    period: tuple[date, date] | None,
    *,
    period_goal: int | None = None,
) -> list[dict[str, Any]]:
    """
    Leads per channel, with the lead rate and each channel's contribution to
    the period goal — so the table answers "which channel is producing leads,
    and how efficiently", not just raw counts.
    """
    if not event_names or period is None:
        return []
    start, end = period
    Traffic, Events, traffic_filters = _channel_models(db, client_id, period)
    rows = (
        db.query(Events.channel, func.coalesce(func.sum(Events.event_count), 0))
        .filter(
            Events.client_id == client_id,
            Events.date >= start,
            Events.date <= end,
            Events.event_name.in_(event_names),
            not_excluded(db, client_id, Events),  # native rows carry page, event, source and date too
        )
        .group_by(Events.channel)
        .all()
    )
    by_channel = {channel: int(total) for channel, total in rows}

    session_rows = (
        db.query(Traffic.channel, func.coalesce(func.sum(Traffic.sessions), 0))
        .filter(
            Traffic.client_id == client_id,
            Traffic.date >= start,
            Traffic.date <= end,
            *traffic_filters,
        )
        .group_by(Traffic.channel)
        .all()
    )
    sessions_by_channel = {channel: float(total or 0) for channel, total in session_rows}
    # Visits with a lead ÷ visits per channel. Native channel observations carry no visits with a lead.
    from app.services import lead_rate

    rate_by_channel = (
        {c: r.rate_pct for c, r in lead_rate.grouped(db, client_id, start, end, FactGa4Traffic.channel).items()}
        if Traffic is FactGa4Traffic else {}
    )

    out: list[dict[str, Any]] = []
    for channel in OrganicChannel:
        leads = by_channel.get(channel, 0)
        if leads <= 0:
            continue
        sessions = sessions_by_channel.get(channel, 0.0)
        out.append(
            {
                "channel": channel.value,
                "label": CHANNEL_LABELS[channel],
                "leads": leads,
                "sessions": sessions,
                "lead_rate": None if rate_by_channel.get(channel) is None else round(rate_by_channel[channel], 2),
                "goal_contribution_pct": (
                    round((leads / period_goal) * 100, 1)
                    if period_goal and period_goal > 0
                    else None
                ),
            }
        )
    return out


def _gsc_property_metrics(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> tuple[float | None, float | None, float | None, float | None, str]:
    """Return impressions, clicks, ctr, avg_position, and source table name."""
    if period is None:
        return None, None, None, None, "gsc_daily"
    start, end = period

    daily_count = (
        db.query(func.count())
        .select_from(FactGscDaily)
        .filter(
            FactGscDaily.client_id == client_id,
            FactGscDaily.date >= start,
            FactGscDaily.date <= end,
        )
        .scalar()
    )
    fact_model = FactGscDaily if daily_count else FactGscPage
    source = "gsc_daily" if daily_count else "gsc_pages"

    row = (
        db.query(
            func.coalesce(func.sum(fact_model.impressions), 0),
            func.coalesce(func.sum(fact_model.clicks), 0),
            func.coalesce(
                func.sum(fact_model.average_position * fact_model.impressions),
                0,
            ),
        )
        .filter(
            fact_model.client_id == client_id,
            fact_model.date >= start,
            fact_model.date <= end,
        )
        .one()
    )
    impressions = float(row[0] or 0)
    clicks = float(row[1] or 0)
    weighted_pos = float(row[2] or 0)
    avg_position = weighted_pos / impressions if impressions > 0 else None
    ctr = (clicks / impressions) * 100 if impressions > 0 else None
    return impressions, clicks, ctr if ctr is not None else None, avg_position, source


def _gsc_totals(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> tuple[float | None, float | None, float | None]:
    impressions, clicks, ctr, _, _ = _gsc_property_metrics(db, client_id, period)
    return impressions, clicks, ctr


def _gsc_weighted_position(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> float | None:
    _, _, _, avg_position, _ = _gsc_property_metrics(db, client_id, period)
    return avg_position


def _period_keyword_readings(db, client_id, period):
    """Current cohort, with observations dated inside the selected period."""
    if period is None:
        return []
    from app.services.decision_measurements import keyword_readings
    start, end = period
    terms = {(row.keyword or "").strip().lower() for row in
             db.query(FactSerKeyword).filter_by(client_id=client_id, is_tracked=True)}
    return [reading for term, reading in keyword_readings(db, client_id, end).items()
            if term in terms and reading["observed_on"] >= start.isoformat()]


def _tracked_keyword_position(db, client_id, period):
    values = [row["position"] for row in _period_keyword_readings(db, client_id, period)
              if row["position"] is not None and 0 < row["position"] <= 100]
    return sum(values) / len(values) if values else None


def _daily_tracked_position_series(db, client_id, period):
    """Each day's mean position of the tracked keywords that rank (1-100) on the primary engine: the rank tracker's
    average position (_tracked_keyword_position) day by day, so its sparkline matches its value."""
    if period is None:
        return []
    start, end = period
    terms = {(row.keyword or "").strip().lower() for row in
             db.query(FactSerKeyword).filter_by(client_id=client_id, is_tracked=True)}
    sums: dict[date, list[float]] = {}
    for day, keyword, position in (
        db.query(FactSerRanking.date, FactSerRanking.keyword, FactSerRanking.position)
        .filter(FactSerRanking.client_id == client_id, FactSerRanking.date >= start, FactSerRanking.date <= end,
                on_primary(db, client_id, FactSerRanking.site_engine_id))
    ):
        pos = ranked(position)
        if pos is None or (keyword or "").strip().lower() not in terms:
            continue
        acc = sums.setdefault(day, [0.0, 0.0])
        acc[0] += pos
        acc[1] += 1
    by_date = {day: total / count for day, (total, count) in sums.items() if count}
    return _fill_daily(period, by_date, forward_fill=True) if by_date else []


def _bing_weighted_position(db, client_id, period):
    """Bing Webmaster's average position, weighted by impressions like Search Console's, for weeks starting in the period."""
    if period is None:
        return None
    from app.models.bing_stats import FactBingQueryStat

    start, end = period
    weighted, impressions = (
        db.query(
            func.sum(FactBingQueryStat.avg_impression_position * FactBingQueryStat.impressions),
            func.sum(FactBingQueryStat.impressions),
        )
        .filter(FactBingQueryStat.client_id == client_id, FactBingQueryStat.week_start >= start,
                FactBingQueryStat.week_start <= end, FactBingQueryStat.avg_impression_position.isnot(None))
        .one()
    )
    return float(weighted) / float(impressions) if impressions else None


def _daily_bing_position_series(db, client_id, period):
    """Bing's weekly impression-weighted position, held across each week: the same source as its value."""
    if period is None:
        return []
    from app.models.bing_stats import FactBingQueryStat

    start, end = period
    rows = (
        db.query(
            FactBingQueryStat.week_start,
            func.sum(FactBingQueryStat.avg_impression_position * FactBingQueryStat.impressions),
            func.sum(FactBingQueryStat.impressions),
        )
        .filter(FactBingQueryStat.client_id == client_id, FactBingQueryStat.week_start >= start,
                FactBingQueryStat.week_start <= end, FactBingQueryStat.avg_impression_position.isnot(None))
        .group_by(FactBingQueryStat.week_start)
        .all()
    )
    by_date = {week: float(w) / float(i) for week, w, i in rows if i}
    return _fill_daily(period, by_date, forward_fill=True) if by_date else []


def _site_visibility(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> float | None:
    """The client's own visibility on the primary engine, read from the same SE Ranking payload as its competitors
    (own_visibility), so it compares like for like. None (unknown) until a sync has recorded it."""
    if period is None:
        return None
    from app.services import own_visibility

    return own_visibility.latest(db, client_id, *period)


def _search_sov(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> float | None:
    """The client's share of the visibility held by it and its competitors: one payload, one scale, one engine."""
    if period is None:
        return None
    from app.services import own_visibility

    return own_visibility.share(db, client_id, *period)


def _keyword_distribution(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> dict[str, int]:
    empty = {"top_3": 0, "top_10": 0, "top_20": 0, "beyond_20": 0, "not_ranking": 0}
    if period is None:
        return empty
    buckets = empty.copy()
    for row in _period_keyword_readings(db, client_id, period):
        position = row["position"]
        if position is None:
            continue
        if position <= 0 or position > 100:
            buckets["not_ranking"] += 1
        elif position <= 3:
            buckets["top_3"] += 1
        elif position <= 10:
            buckets["top_10"] += 1
        elif position <= 20:
            buckets["top_20"] += 1
        else:
            buckets["beyond_20"] += 1
    return buckets


def _ai_tracker_metrics(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> dict[str, float | int | None]:
    """AI presence from the LLM tracker's newest run in the period. It does not track a top-three share, so those are left empty."""
    empty: dict[str, float | int | None] = {"prompt_count": None, "mention_presence": None, "link_presence": None, "mention_top3": None, "link_top3": None}
    if period is None:
        return empty
    from app.llm_visibility import readings

    found = readings.presence(db, client_id, period[0], period[1])
    if found is None:
        return empty
    return {"prompt_count": found["prompts"], "mention_presence": found["mention_pct"], "link_presence": found["cited_pct"], "mention_top3": None, "link_top3": None}


def _ga4_views(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
) -> float | None:
    if period is None:
        return None
    start, end = period
    total = (
        db.query(func.coalesce(func.sum(FactGa4Traffic.views), 0))
        .filter(
            FactGa4Traffic.client_id == client_id,
            FactGa4Traffic.date >= start,
            FactGa4Traffic.date <= end,
        )
        .scalar()
    )
    return float(total or 0)


def _traffic_by_channel(
    db: Session,
    client_id: UUID,
    period: tuple[date, date] | None,
    lead_events: list[str] | None = None,
) -> list[dict[str, Any]]:
    if period is None:
        return []
    start, end = period
    Traffic, Events, traffic_filters = _channel_models(db, client_id, period)
    rows = (
        db.query(
            Traffic.channel,
            func.coalesce(func.sum(Traffic.sessions), 0),
            func.coalesce(func.sum(Traffic.views), 0),
            func.sum(Traffic.engaged_sessions),
        )
        .filter(
            Traffic.client_id == client_id,
            Traffic.date >= start,
            Traffic.date <= end,
            *traffic_filters,
        )
        .group_by(Traffic.channel)
        .all()
    )

    conversions_by_channel: dict[OrganicChannel, int] = {}
    if lead_events:
        lead_rows = (
            db.query(
                Events.channel,
                func.coalesce(func.sum(Events.event_count), 0),
            )
            .filter(
                Events.client_id == client_id,
                Events.date >= start,
                Events.date <= end,
                Events.event_name.in_(lead_events),
                    not_excluded(db, client_id, Events),  # native rows carry page, event, source and date too
            )
            .group_by(Events.channel)
            .all()
        )
        conversions_by_channel = {channel: int(total or 0) for channel, total in lead_rows}

    out: list[dict[str, Any]] = []
    for channel, sessions, views, engaged in rows:
        sessions_f = float(sessions or 0)
        views_f = float(views or 0)
        conversions = conversions_by_channel.get(channel, 0)
        bounce_rate: float | None = None
        if engaged is not None and sessions_f > 0:
            bounce_rate = max(0.0, min(100.0, (1.0 - (float(engaged) / sessions_f)) * 100.0))
        if sessions_f <= 0 and views_f <= 0 and conversions <= 0:
            continue
        out.append(
            {
                "channel": channel.value,
                "label": CHANNEL_LABELS[channel],
                "sessions": sessions_f,
                "views": views_f,
                "conversions": conversions,
                "bounce_rate": bounce_rate,
            }
        )
    return out


# Top pages ranks on a blend rather than conversions alone: a page that
# converts should outrank an equally-trafficked page that does not, but a
# high-traffic or high-impression page with no conversions is often the most
# actionable row on the table and must stay visible. Weights are shares of the
# period total, so they are comparable across very different magnitudes.
TOP_PAGE_WEIGHTS = {"key_events": 0.60, "sessions": 0.25, "impressions": 0.15}


def _share(value: float, total: float) -> float:
    return (value / total) if total > 0 else 0.0


def _top_pages(
    db: Session,
    client_id: UUID,
    gsc_period: tuple[date, date] | None,
    ga4_period: tuple[date, date] | None,
    *,
    lead_events: list[str] | None = None,
    limit: int | None = 10,
    previous_ga4_period: tuple[date, date] | None = None,
) -> list[dict[str, Any]]:
    """
    Pages ranked by contribution to leads, traffic and visibility.

    Previously this was GSC-led — top 10 by clicks, with GA4 joined on, and an
    empty list whenever GSC had no rows. A leads-focused dashboard needs GA4 to
    lead and GSC to be optional.
    """
    ga4_traffic: dict[str, tuple[float, float]] = {}
    ga4_events: dict[str, float] = {}
    if ga4_period is not None:
        ga4_start, ga4_end = ga4_period
        for url, sessions, views in (
            db.query(
                FactGa4Traffic.normalized_url,
                func.coalesce(func.sum(FactGa4Traffic.sessions), 0),
                func.coalesce(func.sum(FactGa4Traffic.views), 0),
            )
            .filter(
                FactGa4Traffic.client_id == client_id,
                FactGa4Traffic.date >= ga4_start,
                FactGa4Traffic.date <= ga4_end,
            )
            .group_by(FactGa4Traffic.normalized_url)
            .all()
        ):
            ga4_traffic[url] = (float(sessions or 0), float(views or 0))

        if lead_events:
            for url, events in (
                db.query(
                    FactGa4Event.normalized_url,
                    func.coalesce(func.sum(FactGa4Event.event_count), 0),
                )
                .filter(
                    FactGa4Event.client_id == client_id,
                    FactGa4Event.date >= ga4_start,
                    FactGa4Event.date <= ga4_end,
                    FactGa4Event.event_name.in_(lead_events),
                    not_excluded(db, client_id),
                )
                .group_by(FactGa4Event.normalized_url)
                .all()
            ):
                ga4_events[url] = float(events or 0)

    gsc_by_url: dict[str, tuple[float, float]] = {}
    if gsc_period is not None:
        gsc_start, gsc_end = gsc_period
        for url, impressions, clicks in (
            db.query(
                FactGscPage.normalized_url,
                func.coalesce(func.sum(FactGscPage.impressions), 0),
                func.coalesce(func.sum(FactGscPage.clicks), 0),
            )
            .filter(
                FactGscPage.client_id == client_id,
                FactGscPage.date >= gsc_start,
                FactGscPage.date <= gsc_end,
            )
            .group_by(FactGscPage.normalized_url)
            .all()
        ):
            gsc_by_url[url] = (float(impressions or 0), float(clicks or 0))

    urls = set(ga4_traffic) | set(ga4_events) | set(gsc_by_url)
    if not urls:
        return []

    total_events = sum(ga4_events.values())
    total_sessions = sum(sessions for sessions, _ in ga4_traffic.values())
    total_impressions = sum(impressions for impressions, _ in gsc_by_url.values())

    # Do not limit the previous cohort: a current top page may have ranked
    # below the old top ten. An absent page is zero only when the caller has
    # verified complete source coverage for both equal-length periods.
    prior = {row["page"]: row for row in _top_pages(
        db, client_id, None, previous_ga4_period, lead_events=lead_events, limit=None
    )} if previous_ga4_period else {}
    pages: list[dict[str, Any]] = []
    for url in urls:
        sessions, views = ga4_traffic.get(url, (0.0, 0.0))
        key_events = ga4_events.get(url, 0.0)
        impressions, clicks = gsc_by_url.get(url, (0.0, 0.0))
        score = (
            TOP_PAGE_WEIGHTS["key_events"] * _share(key_events, total_events)
            + TOP_PAGE_WEIGHTS["sessions"] * _share(sessions, total_sessions)
            + TOP_PAGE_WEIGHTS["impressions"] * _share(impressions, total_impressions)
        )
        pages.append(
            {
                "page": url,
                "ga4_sessions": sessions,
                "ga4_views": views,
                "previous_ga4_sessions": prior.get(url, {}).get("ga4_sessions", 0.0) if previous_ga4_period else None,
                "previous_ga4_views": prior.get(url, {}).get("ga4_views", 0.0) if previous_ga4_period else None,
                "previous_ga4_key_events": prior.get(url, {}).get("ga4_key_events", 0.0) if previous_ga4_period and lead_events else None,
                "previous_lead_events_per_100_sessions": prior.get(url, {}).get("lead_events_per_100_sessions") if previous_ga4_period and lead_events else None,
                "ga4_key_events": key_events,
                # Lead events per 100 sessions, not the share of sessions with a lead (that is
                # services/lead_rate): one session can send several. Named for what it is.
                "lead_events_per_100_sessions": (
                    round((key_events / sessions) * 100, 2) if sessions > 0 else None
                ),
                "gsc_impressions": impressions,
                "gsc_clicks": clicks,
                "rank_score": round(score, 6),
            }
        )

    pages.sort(key=lambda row: (row["rank_score"], row["ga4_sessions"]), reverse=True)
    return pages if limit is None else pages[:limit]


def _gsc_source_breakdown(db, client_id, period):
    if period is None:
        return {"properties": [], "combined_history": False}
    start, end = period
    rows = db.query(FactGscDaily.gsc_site_url, func.sum(FactGscDaily.clicks),
        func.sum(FactGscDaily.impressions), func.sum(FactGscDaily.average_position * FactGscDaily.impressions),
        func.count(func.distinct(FactGscDaily.date))).filter(FactGscDaily.client_id == client_id,
            FactGscDaily.date >= start, FactGscDaily.date <= end).group_by(FactGscDaily.gsc_site_url).all()
    properties = [{"property": site or "Legacy / source not recorded", "clicks": float(clicks or 0),
        "impressions": float(impressions or 0), "average_position": float(weighted / impressions) if impressions else None,
        "observed_days": days, "provenance_known": bool(site)} for site, clicks, impressions, weighted, days in rows]
    return {"properties": properties, "combined_history": sum(item["provenance_known"] for item in properties) > 1,
        "note": "Combined history sums the configured Search Console properties. Original domains are shown separately; canonical page aliases are used for page-level engine evidence. Search Console page/query reports have different coverage from property totals."}


def build_dashboard(db: Session, client: Client, from_date: date, to_date: date) -> dict[str, Any]:
    watermarks = _load_watermarks(db, client.id)
    prev_from, prev_to = previous_period(from_date, to_date)

    ga4_current = _effective_range(from_date, to_date, watermarks.get("ga4"))
    ga4_previous = _comparison_range(from_date, to_date, ga4_current, watermarks.get("ga4"))
    gsc_current = _effective_range(from_date, to_date, watermarks.get("gsc_pages"))
    gsc_previous = _comparison_range(from_date, to_date, gsc_current, watermarks.get("gsc_pages"))
    ser_current = _effective_range(from_date, to_date, watermarks.get("se_ranking_search"))
    ser_previous = _comparison_range(from_date, to_date, ser_current, watermarks.get("se_ranking_search"))
    from app.llm_visibility import readings as llm_readings

    # The LLM tracker runs now and then and has no watermark: its window is the picked period up to its newest run,
    # compared with the same length before it, when it ran then too.
    llm_through = llm_readings.latest_run_date(db, client.id, to_date)
    ai_current = (from_date, min(to_date, llm_through)) if llm_through and llm_through >= from_date else None
    prior_through = llm_readings.latest_run_date(db, client.id, prev_to)
    ai_previous = (prev_from, prev_to) if ai_current and prior_through and prior_through >= prev_from else None

    lead_events = _lead_event_names(db, client.id)
    conversions_configured = len(lead_events) > 0

    current_leads = _sum_leads(db, client.id, lead_events, ga4_current)
    previous_leads = _sum_leads(db, client.id, lead_events, ga4_previous)
    current_sessions = _sum_sessions(db, client.id, ga4_current)
    previous_sessions = _sum_sessions(db, client.id, ga4_previous)
    from app.services.lead_measurements import session_lead_measurement
    from app.services.decision_measurements import lead_rate_target
    session_now = session_lead_measurement(db, client, *ga4_current) if ga4_current else None
    session_before = session_lead_measurement(db, client, *ga4_previous) if ga4_previous else None
    # One lead rate: visits with a lead ÷ visits (services/lead_rate), the same number as session_lead_rate.
    current_lead_rate = session_now.get("conversion_rate_pct") if session_now else None
    previous_lead_rate = session_before.get("conversion_rate_pct") if session_before else None

    gsc_impressions_current, gsc_clicks_current, gsc_ctr_current = _gsc_totals(
        db, client.id, gsc_current
    )
    gsc_impressions_previous, gsc_clicks_previous, gsc_ctr_previous = _gsc_totals(
        db, client.id, gsc_previous
    )

    # Three average positions that measure different things, each returned on its own (never one standing in for
    # another): Search Console's is weighted by impressions over every query; the rank tracker's is the plain mean of
    # the tracked keywords that rank, on one engine (named alongside); Bing's is weighted by impressions like Google's.
    tracked_position_current = _tracked_keyword_position(db, client.id, ser_current)
    tracked_position_previous = _tracked_keyword_position(db, client.id, ser_previous)
    gsc_position_current = _gsc_weighted_position(db, client.id, gsc_current)
    gsc_position_previous = _gsc_weighted_position(db, client.id, gsc_previous)
    tracked_engine = describe_engine(db, client.id)

    ai_current_metrics = _ai_tracker_metrics(db, client.id, ai_current)
    ai_previous_metrics = _ai_tracker_metrics(db, client.id, ai_previous)

    search_visibility_current = _site_visibility(db, client.id, ser_current)
    search_visibility_previous = _site_visibility(db, client.id, ser_previous)

    # The goal in force now, not the twelve-month target: judging a thirty-day
    # review against next September's number makes an on-track client look like
    # a failing one.
    monthly_goal, goal_checkpoint = current_lead_goal(client, on=to_date)
    period_goal, goal_period_days = period_lead_goal(monthly_goal, from_date, to_date)
    progress_pct: float | None = None
    if period_goal and current_leads is not None:
        progress_pct = (current_leads / period_goal) * 100

    pillar_goals = current_pillar_goals(client, on=to_date)
    bing_start, bing_end = gsc_current if gsc_current else (from_date, to_date)
    bing_impr_cur, bing_clicks_cur = bing_search_totals(db, client.id, bing_start, bing_end)
    bing_position_current = _bing_weighted_position(db, client.id, (bing_start, bing_end))
    bing_position_previous = _bing_weighted_position(db, client.id, gsc_previous)

    monthly_impressions_goal = pillar_goals["monthly_gsc_impressions"]
    period_impressions_goal, _ = period_lead_goal(monthly_impressions_goal, from_date, to_date)
    impressions_goal_progress_pct: float | None = None
    # Sources are never added together: the impressions and clicks goals are Search Console goals, measured
    # against Search Console only. Bing is reported beside them, on its own. (Goals set before this were set on
    # Search Console + Bing and may need resetting.)
    if period_impressions_goal and gsc_impressions_current is not None:
        impressions_goal_progress_pct = (gsc_impressions_current / period_impressions_goal) * 100

    ai_visibility_goal = pillar_goals["ai_visibility_pct"]
    ai_mention_current = ai_current_metrics["mention_presence"]
    ai_visibility_progress_pct: float | None = None
    if ai_visibility_goal and ai_mention_current is not None:
        ai_visibility_progress_pct = (ai_mention_current / ai_visibility_goal) * 100

    monthly_traffic_goal = pillar_goals["monthly_sessions"]
    period_traffic_goal, _ = period_lead_goal(monthly_traffic_goal, from_date, to_date)
    traffic_goal_progress_pct: float | None = None
    if period_traffic_goal and current_sessions is not None:
        traffic_goal_progress_pct = (current_sessions / period_traffic_goal) * 100

    monthly_clicks_goal = pillar_goals["monthly_gsc_clicks"]
    period_clicks_goal, _ = period_lead_goal(monthly_clicks_goal, from_date, to_date)
    clicks_goal_progress_pct: float | None = None
    if period_clicks_goal and gsc_clicks_current is not None:
        clicks_goal_progress_pct = (gsc_clicks_current / period_clicks_goal) * 100

    sessions_series, views_series = _daily_ga4_traffic_series(db, client.id, ga4_current)
    leads_series = _daily_leads_series(db, client.id, lead_events, ga4_current)
    lead_rate_series = _daily_lead_rate_series(db, client.id, ga4_current)
    gsc_impr_series, gsc_clicks_series, gsc_ctr_series, gsc_pos_series = _daily_gsc_series(
        db, client.id, gsc_current
    )
    ai_series = _daily_ai_presence_series(db, client.id, ai_current)
    visibility_series = _daily_site_visibility_series(db, client.id, ser_current)
    tracked_position_series = _daily_tracked_position_series(db, client.id, ser_current)
    bing_position_series = _daily_bing_position_series(db, client.id, (bing_start, bing_end))

    picked_days = (to_date - from_date).days + 1

    # Baseline follows the selected date filter; period totals are scaled to monthly for comparison.
    baseline_payload = _baseline_comparison(
        client,
        current_sessions=current_sessions,
        current_leads=current_leads,
        current_lead_rate=current_lead_rate,
        current_window=ga4_current,
        sessions_series=sessions_series,
        leads_series=leads_series,
        lead_rate_series=lead_rate_series,
        monthly_actuals=_monthly_lead_actuals(
            db,
            client.id,
            lead_events,
            since=client.baseline_period_start or client.baseline_as_of,
        ),
        # The charts follow the date filter, and carry the period before it so
        # the two can be laid over each other.
        # The length is the picked range, not the clamped one: the chart's label
        # describes what the user chose, even where GA4 has yet to catch up.
        cumulative={
            "window_days": picked_days,
            "current": _cumulative_series(db, client.id, lead_events, ga4_current),
            "previous": _cumulative_series(db, client.id, lead_events, ga4_previous),
        },
    )

    from app.services.service_reporting import build_service_reporting, has_native_coverage
    from app.services.dashboard_exploration import visibility_detail, prompt_detail
    prior_channels = _traffic_by_channel(db, client.id, ga4_previous, lead_events)
    page_comparison_ready = has_native_coverage(db, client.id, ga4_current) and has_native_coverage(db, client.id, ga4_previous)
    return {
        "exploration": {
            "visibility": visibility_detail(db, client.id, ser_current, ser_previous),
            "prompts": prompt_detail(db, client.id, ai_current),
            "previous_prompts": prompt_detail(db, client.id, ai_previous),
            "previous_channels": prior_channels if ga4_previous else None,
            "previous_sessions_series": _daily_ga4_traffic_series(db, client.id, ga4_previous)[0],
            "previous_leads_series": _daily_leads_series(db, client.id, lead_events, ga4_previous),
        },
        "service_reporting": build_service_reporting(db, client, ga4_current, ga4_previous),
        "period": {
            "from": from_date.isoformat(),
            "to": to_date.isoformat(),
            "previous_from": prev_from.isoformat(),
            "previous_to": prev_to.isoformat(),
        },
        "baseline": baseline_payload,
        "search_console_sources": _gsc_source_breakdown(db, client.id, gsc_current),
        "freshness": _freshness(watermarks),
        "effective_periods": {
            source: {"current": [d.isoformat() for d in current] if current else None,
                     "previous": [d.isoformat() for d in previous] if previous else None}
            for source, current, previous in (("ga4", ga4_current, ga4_previous),
                ("gsc", gsc_current, gsc_previous), ("rankings", ser_current, ser_previous),
                ("ai", ai_current, ai_previous))
        },
        "conversions": {
            "configured": conversions_configured,
            "session_measurement": session_now,
            "session_lead_rate": _period_metric(session_now.get("conversion_rate_pct") if session_now else None,
                session_before.get("conversion_rate_pct") if session_before else None),
            "lead_sessions": _period_metric(session_now.get("lead_sessions") if session_now else None,
                session_before.get("lead_sessions") if session_before else None),
            "session_rate_target_pct": lead_rate_target(db, client.id),
            "lead_events": lead_events,
            "leads": _period_metric(current_leads, previous_leads, leads_series),
            "lead_rate": _period_metric(current_lead_rate, previous_lead_rate, lead_rate_series),
            "leads_by_channel": _leads_by_channel(
                db, client.id, lead_events, ga4_current, period_goal=period_goal
            ),
            "monthly_lead_goal": monthly_goal,
            "period_lead_goal": period_goal,
            "goal_period_days": goal_period_days,
            "goal_progress_pct": progress_pct,
            # Which step of the plan this goal is, so the dashboard can say so
            # rather than presenting a number with no provenance.
            "goal_checkpoint": (
                {
                    "month": goal_checkpoint.month,
                    "due": goal_checkpoint.due.isoformat() if goal_checkpoint.due else None,
                    "projected": goal_checkpoint.projected,
                    "overridden": goal_checkpoint.overridden,
                }
                if goal_checkpoint
                else None
            ),
            "goal_schedule": schedule_payload(client, on=to_date),
            "final_lead_goal": client.monthly_lead_goal,
            "leads_series": leads_series,
        },
        "visibility": {
            "monthly_impressions_goal": monthly_impressions_goal,
            "period_impressions_goal": period_impressions_goal,
            "impressions_goal_progress_pct": impressions_goal_progress_pct,
            "impressions_goal_source": "search_console",
            # Bing Webmaster, on its own: never added to Search Console.
            "bing_impressions": bing_impr_cur,
            "ai_visibility_goal": ai_visibility_goal,
            "ai_visibility_progress_pct": ai_visibility_progress_pct,
            "search": {
                # The client's own visibility from SE Ranking's competitor payload, on the primary engine; the
                # sparkline is the same reading day by day. None until a sync has recorded it.
                "search_visibility": _period_metric(
                    search_visibility_current,
                    search_visibility_previous,
                    visibility_series,
                ),
                "search_visibility_source": "se_ranking_competitor_metrics" if search_visibility_current is not None else None,
                "search_visibility_engine": tracked_engine,
                # A share has no daily reading of its own, so no sparkline rather than another number's.
                "search_sov": _period_metric(
                    _search_sov(db, client.id, ser_current),
                    _search_sov(db, client.id, ser_previous),
                ),
                "search_sov_source": "competitor_visibility",
                "gsc_impressions": _period_metric(
                    gsc_impressions_current, gsc_impressions_previous, gsc_impr_series
                ),
                "gsc_average_position": _period_metric(
                    gsc_position_current, gsc_position_previous, gsc_pos_series
                ),
                "tracked_average_position": _period_metric(
                    tracked_position_current, tracked_position_previous, tracked_position_series
                ),
                "tracked_position_engine": tracked_engine,
                "bing_average_position": _period_metric(
                    bing_position_current, bing_position_previous, bing_position_series
                ),
                "keyword_distribution": _keyword_distribution(db, client.id, ser_current),
            },
            "ai": {
                "mention_presence": _period_metric(
                    ai_current_metrics["mention_presence"],
                    ai_previous_metrics["mention_presence"],
                    ai_series["mention_presence"],
                ),
                "link_presence": _period_metric(
                    ai_current_metrics["link_presence"],
                    ai_previous_metrics["link_presence"],
                    ai_series["link_presence"],
                ),
                "mention_top3_presence": _period_metric(
                    ai_current_metrics["mention_top3"],
                    ai_previous_metrics["mention_top3"],
                    ai_series["mention_top3"],
                ),
                "link_top3_presence": _period_metric(
                    ai_current_metrics["link_top3"],
                    ai_previous_metrics["link_top3"],
                    ai_series["link_top3"],
                ),
                "prompt_count": ai_current_metrics["prompt_count"],
                "tracked_prompt_source": "llm_tracker",
            },
        },
        "traffic": {
            "monthly_traffic_goal": monthly_traffic_goal,
            "period_traffic_goal": period_traffic_goal,
            "traffic_goal_progress_pct": traffic_goal_progress_pct,
            "monthly_clicks_goal": monthly_clicks_goal,
            "period_clicks_goal": period_clicks_goal,
            "clicks_goal_progress_pct": clicks_goal_progress_pct,
            "clicks_goal_source": "search_console",
            "bing_clicks": bing_clicks_cur,
            "gsc_clicks": _period_metric(
                gsc_clicks_current, gsc_clicks_previous, gsc_clicks_series
            ),
            "gsc_ctr": _period_metric(gsc_ctr_current, gsc_ctr_previous, gsc_ctr_series),
            "ga4_sessions": _period_metric(current_sessions, previous_sessions, sessions_series),
            "ga4_reported_sessions": _period_metric(session_now.get("sessions") if session_now else None,
                session_before.get("sessions") if session_before else None),
            "ga4_views": _period_metric(
                _ga4_views(db, client.id, ga4_current),
                _ga4_views(db, client.id, ga4_previous),
                views_series,
            ),
            "by_channel": _traffic_by_channel(db, client.id, ga4_current, lead_events),
            "top_pages": _top_pages(
                db, client.id, gsc_current, ga4_current, lead_events=lead_events,
                previous_ga4_period=ga4_previous if page_comparison_ready else None
            ),
        },
    }
