"""The site-wide lead rate for a period, in the shape the dashboard, engine, BI and reviews read.

It used to ask GA4 live for each period. It now reads the visits with a lead the GA4 sync stores
(services/lead_rate), so this number, the page rates, the channel rates, the daily series and
the baseline are one division of the same rows. `app.ga4_reconcile` still asks GA4 live to check
the stored numbers.
"""

from app.services import lead_rate


def session_lead_measurement(db, client, start, end):
    from app.services.lead_conversions import counted_events

    names = sorted(set(counted_events(db, client)))
    base = {"basis": "sessions_with_selected_lead_event", "period": [start.isoformat(), end.isoformat()],
        "lead_events": names, "channel_scope": "all_channels", "path_scope": client.path_prefix}
    if not names:
        return {**base, "status": "not_configured", "sessions": None, "lead_sessions": None, "conversion_rate_pct": None}
    m = lead_rate.measure(db, client.id, start, end)
    if m.remeasuring:
        return {**base, "status": "remeasuring", "reason": lead_rate.REMEASURING, "sessions": int(m.sessions),
            "lead_sessions": None, "conversion_rate_pct": None}
    if m.sessions <= 0:
        return {**base, "status": "no_sessions", "reason": "No visits in this period", "sessions": 0,
            "lead_sessions": None, "conversion_rate_pct": None}
    if not m.measured:
        return {**base, "status": "unavailable", "reason": lead_rate.NOT_MEASURED, "sessions": int(m.sessions),
            "lead_sessions": None, "conversion_rate_pct": None}
    return {**base, "status": "measured", "sessions": int(m.sessions), "lead_sessions": int(m.lead_sessions or 0),
        "conversion_rate_pct": m.rate_pct}
