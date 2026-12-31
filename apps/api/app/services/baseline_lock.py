"""Lock a baseline as a version, and read the versions back.

Anyone on staff may lock. What stops a bad baseline is not who, but the rules:
every blocker the analysis raised has to be acknowledged, a re-baseline has to say
why, and the numbers are recomputed here from the source so the screen cannot
hand in figures of its own.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.baseline import BaselineVersion
from app.models.client import Client
from app.schemas import BaselineLockRequest, ClientUpdate
from app.services import baseline_pillars, baseline_series, clients as client_service, lead_conversions
from app.services.decision_measurements import lead_rate_target

INITIAL = "initial"
REBASELINE_REASONS = {
    "relaunch": "The site was relaunched or migrated",
    "tracking_change": "Lead or traffic tracking changed",
    "definition_change": "What counts as a lead changed",
    "correction": "The earlier baseline was wrong",
}
MIN_NOTE_CHARS = 10
GOAL_HORIZON_MONTHS = 12


def _summary(row: BaselineVersion) -> dict[str, Any]:
    num = lambda value: None if value is None else float(value)  # noqa: E731
    return {
        "version": row.version,
        "status": row.status,
        "reason_code": row.reason_code,
        "reason_note": row.reason_note,
        "locked_by": row.locked_by,
        "locked_at": row.locked_at.isoformat() if row.locked_at else None,
        "method_version": row.method_version,
        "source_type": row.source_type,
        "regime_start": row.regime_start,
        "window_from": row.window_from,
        "window_to": row.window_to,
        "lead_events": row.lead_events,
        "acknowledged": row.acknowledged,
        "monthly_sessions": num(row.monthly_sessions),
        "monthly_organic_sessions": num(row.monthly_organic_sessions),
        "lead_rate_pct": num(row.lead_rate_pct),
        "monthly_leads": num(row.monthly_leads),
        "goal_monthly_leads": num(row.goal_monthly_leads),
        "goals": (row.snapshot or {}).get("goals"),
        "has_pillars": bool((row.snapshot or {}).get("pillars")),
    }


def list_versions(db: Session, client: Client) -> list[dict[str, Any]]:
    rows = (
        db.query(BaselineVersion)
        .filter(BaselineVersion.client_id == client.id)
        .order_by(BaselineVersion.version.desc())
        .all()
    )
    return [_summary(row) for row in rows]


def get_version(db: Session, client: Client, version: int) -> dict[str, Any] | None:
    row = (
        db.query(BaselineVersion)
        .filter(BaselineVersion.client_id == client.id, BaselineVersion.version == version)
        .one_or_none()
    )
    return None if row is None else {**_summary(row), "snapshot": row.snapshot}


def _projection_record(result: dict[str, Any], version: int, window_end: date, window_start: date) -> dict[str, Any]:
    """The shape the dashboard already reads, plus what says how it was made."""
    projection = result["projection"]
    days = (window_end - window_start).days + 1
    return {
        "generated_on": date.today().isoformat(),
        "baseline_as_of": window_end.isoformat(),
        "window": {
            "from": window_start.isoformat(),
            "to": window_end.isoformat(),
            "period_days": days,
            "scaled_to_days": 30,
            "requested_from": window_start.isoformat(),
            "requested_days": days,
            "fully_covered": True,
        },
        "plan": projection["plan"],
        "plan_label": projection["plan_label"],
        "goal_horizon_months": projection["goal_horizon_months"],
        "suggested_monthly_lead_goal": projection["suggested_monthly_lead_goal"],
        "checkpoints": projection["checkpoints"],
        "baseline_version": version,
        "method_version": result["method_version"],
        "goal_basis": result["goal_basis"],
        "ranges": result["ranges"],
    }


def goal_state(db: Session, client: Client) -> dict[str, Any]:
    """The plan-end goal now, and the one the newest locked baseline's projection gives."""
    newest = (
        db.query(BaselineVersion)
        .filter(BaselineVersion.client_id == client.id)
        .order_by(BaselineVersion.version.desc())
        .first()
    )
    suggested = None
    pillar_goals = None
    if newest is not None:
        raw_suggested = ((newest.snapshot or {}).get("projection") or {}).get("suggested_monthly_lead_goal")
        if raw_suggested is not None:
            suggested = int(raw_suggested) or None
        pillar_goals = (newest.snapshot or {}).get("goals")
    return {
        "current": client.monthly_lead_goal,
        "suggested": suggested,
        "version": newest.version if newest else None,
        "target_lead_rate_pct": lead_rate_target(db, client.id),
        "pillar_goals": pillar_goals,
    }


def update_pillar_goals(db: Session, client: Client, payload: Any) -> None:
    """Update the 3-pillar goals stored on the newest locked baseline version (if any)."""
    newest = (
        db.query(BaselineVersion)
        .filter(BaselineVersion.client_id == client.id)
        .order_by(BaselineVersion.version.desc())
        .first()
    )
    if newest is None:
        return
    existing = dict((newest.snapshot or {}).get("goals") or {})
    existing["monthly_leads"] = int(payload.monthly_lead_goal)
    if getattr(payload, "monthly_traffic_goal", None) is not None:
        existing["monthly_traffic"] = int(payload.monthly_traffic_goal)
    if getattr(payload, "monthly_visibility_impressions_goal", None) is not None:
        existing["monthly_visibility_impressions"] = int(payload.monthly_visibility_impressions_goal)
    if getattr(payload, "monthly_visibility_clicks_goal", None) is not None:
        existing["monthly_visibility_clicks"] = int(payload.monthly_visibility_clicks_goal)
    if getattr(payload, "ai_visibility_pct_goal", None) is not None:
        existing["ai_visibility_pct"] = round(float(payload.ai_visibility_pct_goal), 1)
    newest.snapshot = {**(newest.snapshot or {}), "goals": existing}
    db.commit()


def lock(db: Session, client: Client, user_email: str, request: BaselineLockRequest) -> dict[str, Any]:
    client = (
        db.query(Client)
        .filter(Client.id == client.id)
        .with_for_update()
        .populate_existing()
        .one()
    )
    result = baseline_series.build_result(
        db,
        client,
        source=request.source,
        csv_text=request.csv_text,
        regime_start=request.regime_start,
        lead_events=request.lead_events or None,
        half_life_months=request.half_life_months,
        acknowledged=request.acknowledged,
        months=request.months,
        as_of=request.as_of,
    )
    # One definition of a lead: the events this baseline counted must be the ones the
    # dashboard, alerts and results count. A difference is agreed to, not assumed.
    lead_change: dict[str, list[str]] | None = None
    if result["source"]["type"] == "ga4":
        used = result["source"]["lead_events"]
        lead_change = lead_conversions.diff(db, client.id, used)
        if lead_change.get("engagement"):
            raise ValueError(
                f"{', '.join(lead_change['engagement'])} is marked as engagement, which never counts as a lead. "
                "Take it out of this baseline's events, or change its type in conversion settings if it is a lead."
            )
        if lead_change["add"] or lead_change["remove"]:
            if not request.sync_lead_conversions:
                raise ValueError(
                    "These lead events differ from the client's lead conversions, which the home screen, "
                    f"alerts and results count: locking {lead_conversions.describe(lead_change)}. "
                    "Agree to update the lead conversions to match, or change the events."
                )

    open_blockers = [
        flag for flag in result["flags"] if flag["level"] == baseline_series.BLOCKER and not flag["acknowledged"]
    ]
    if open_blockers:
        raise ValueError(
            "Acknowledge or fix these before locking: "
            + "; ".join(f"{flag['code']} — {flag['message']}" for flag in open_blockers)
        )

    from app.services import lead_remeasure

    measured_before = lead_remeasure.events_to_measure(db, client)
    if lead_change and (lead_change["add"] or lead_change["remove"]):
        lead_conversions.sync(db, client.id, used)
        from app.services.workspace_remeasure import protect_legacy_change
        protect_legacy_change(db, client, measured_before)

    latest = (
        db.query(BaselineVersion.version)
        .filter(BaselineVersion.client_id == client.id)
        .order_by(BaselineVersion.version.desc())
        .first()
    )
    version = (latest[0] + 1) if latest else 1
    note = (request.reason_note or "").strip() or None
    if version == 1:
        reason = request.reason_code or INITIAL
        if reason != INITIAL:
            raise ValueError("The first baseline's reason is “initial”.")
    else:
        reason = request.reason_code or ""
        if reason not in REBASELINE_REASONS:
            raise ValueError(
                "A new baseline needs a reason: " + ", ".join(REBASELINE_REASONS) + "."
            )
        if not note or len(note) < MIN_NOTE_CHARS:
            raise ValueError(f"Say why in a sentence (at least {MIN_NOTE_CHARS} characters).")

    if result["baseline"].get("lead_rate_pct") is None:
        raise ValueError("There is no lead rate yet: visits with a lead aren't measured for these months. Re-pull GA4 history first.")
    window = result["window"]
    window_start = date(int(window["from"][:4]), int(window["from"][5:7]), 1)
    window_end = baseline_series.month_end(window["to"])
    baseline, goal = result["baseline"], result["goal_basis"]
    source = result["source"]
    pillars = baseline_pillars.build_pillars_snapshot(
        db,
        client,
        as_of=request.as_of or window_end,
        lead_events=source.get("lead_events") or None,
    )
    snapshot = {**result, "pillars": pillars}
    row = BaselineVersion(
        client_id=client.id,
        version=version,
        reason_code=reason,
        reason_note=note,
        locked_by=user_email,
        status=result["status"],
        method_version=result["method_version"],
        source_type=source["type"],
        regime_start=window["regime_start"],
        window_from=window["from"],
        window_to=window["to"],
        lead_events=source.get("lead_events") or [],
        acknowledged=sorted(set(request.acknowledged)),
        monthly_sessions=Decimal(str(baseline["monthly_sessions"])),
        monthly_organic_sessions=(
            None if baseline["monthly_organic_sessions"] is None else Decimal(str(baseline["monthly_organic_sessions"]))
        ),
        lead_rate_pct=Decimal(str(baseline["lead_rate_pct"])),
        monthly_leads=Decimal(str(baseline["monthly_leads"])),
        goal_monthly_leads=Decimal(str(goal["monthly_leads"])),
        snapshot=snapshot,
    )
    db.add(row)
    db.flush()

    # The plan-end goal comes from this baseline's own projection. Left at an old value
    # it sat beside a near-term target from the new projection, and the home screen
    # showed two baselines at once.
    suggested_goal = int(result["projection"]["suggested_monthly_lead_goal"])
    goal_to_set = request.monthly_lead_goal if request.monthly_lead_goal is not None else suggested_goal
    proj = result["projection"]
    pillar_goals = {
        "monthly_leads": int(goal_to_set),
        "monthly_traffic": (
            int(request.monthly_traffic_goal)
            if request.monthly_traffic_goal is not None
            else proj.get("suggested_monthly_traffic_goal")
        ),
        "monthly_visibility_impressions": (
            int(request.monthly_visibility_impressions_goal)
            if request.monthly_visibility_impressions_goal is not None
            else proj.get("suggested_monthly_visibility_impressions_goal")
        ),
        "monthly_visibility_clicks": (
            int(request.monthly_visibility_clicks_goal)
            if request.monthly_visibility_clicks_goal is not None
            else proj.get("suggested_monthly_visibility_clicks_goal")
        ),
        "ai_visibility_pct": (
            round(float(request.ai_visibility_pct_goal), 1)
            if request.ai_visibility_pct_goal is not None
            else proj.get("suggested_ai_visibility_pct_goal")
        ),
    }
    row.snapshot = {**row.snapshot, "goals": pillar_goals}
    update = {
        "baseline_as_of": window_end,
        "baseline_period_start": window_start,
        "baseline_period_end": window_end,
        "baseline_monthly_sessions": int(round(baseline["monthly_sessions"])),
        "baseline_monthly_leads": int(round(baseline["monthly_leads"])),
        "baseline_lead_rate_pct": baseline["lead_rate_pct"],
        "baseline_source": "baseline_series",
        "baseline_notes": f"v{version} {reason}" + (f": {note}" if note else ""),
        "baseline_projection_json": _projection_record(result, version, window_end, window_start),
    }
    update["monthly_lead_goal"] = int(goal_to_set)
    if request.target_lead_rate_pct is not None:
        from app.models.decision import DecisionThreshold
        rate_goal = db.query(DecisionThreshold).filter_by(client_id=client.id).one_or_none()
        if rate_goal is None:
            rate_goal = DecisionThreshold(client_id=client.id, thresholds={})
            db.add(rate_goal)
        rate_goal.thresholds = {**(rate_goal.thresholds or {}), "target_session_lead_rate_pct": request.target_lead_rate_pct}
        # Keep the chosen target with the frozen version as well as live settings.
        row.snapshot = {**row.snapshot, "target_session_lead_rate_pct": request.target_lead_rate_pct}
    client_service.update_client(db, client, ClientUpdate(**update))  # commits
    # New lead events: the stored history was measured with the old ones. Queue the re-pull (after the
    # lock is saved); lead rates read "remeasuring" until it lands.
    remeasure = lead_remeasure.queue_if_changed(db, client, measured_before, "Baseline lock changed the lead events")

    return {
        "version": _summary(row),
        "lead_conversions_changed": lead_change if lead_change and (lead_change["add"] or lead_change["remove"]) else None,
        "monthly_lead_goal": client.monthly_lead_goal,
        "suggested_monthly_lead_goal": suggested_goal,
        "goal_set_by_lock": request.monthly_lead_goal is None,
        "target_lead_rate_pct": lead_rate_target(db, client.id),
        "pillar_goals": pillar_goals,
        "lead_remeasure": remeasure,
    }
