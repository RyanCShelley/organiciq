"""The same source-backed report payload for the workspace folder and chat."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.backfill import SOURCE_LAG_DAYS
from app.core.urls import normalize_path_prefix
from app.models.client import Client
from app.models.gsc import FactGscDaily
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.services.pilot_lead_measurement import LeadSessionPeriod, WINDOW_DAYS, measure_pilot_leads

GSC_SOURCE = "Google Search Console"
GA4_SOURCE = "GA4"
GA4_METRICS = ("visits", "leads", "lead_rate", "paid_leads")
MIN_REPORT_END = date(2000, 1, 1)
UNVERIFIED_TRAFFIC = "GA4 does not have verified visits for every day in this period."
LEAD_REASONS = {
    "no_lead_events": "Confirm which GA4 events count as leads.",
    "remeasuring": "GA4 lead sessions are being remeasured.",
    "unsupported_business_model": "This client needs verified purchase or mixed conversion data.",
    "unsupported_purchase_event": "Purchase data needs verified order IDs.",
    "unsupported_exclusion": "An event-specific exclusion cannot be applied to stored lead sessions.",
    "lead_mismatch": "GA4 lead sessions did not reconcile to visits for this period.",
    "unmeasured_lead_sessions": "Some GA4 visits have no measured lead sessions.",
}


def _metric(value, previous, source: str, reason: str | None = None, previous_reason: str | None = None) -> dict:
    return {"value": value, "previous": previous, "source": source,
            "reason": reason, "previous_reason": previous_reason}


def _unavailable(names: tuple[str, ...], source: str, reason: str) -> dict:
    return {name: _metric(None, None, source, reason, reason) for name in names}


def _gsc_periods(db: Session, client: Client, previous_start: date, start: date, end: date, closed_through: date,
                 verified: bool) -> dict:
    names = ("clicks", "impressions")
    if not verified:
        return _unavailable(names, GSC_SOURCE, "Confirm the listing and reconcile the totals in Search Console.")
    listing = db.query(Integration.external_property_id).filter(
        Integration.client_id == client.id,
        Integration.provider == IntegrationProvider.GSC,
        Integration.connection_status == ConnectionStatus.CONNECTED,
    ).scalar()
    if not listing:
        return _unavailable(names, GSC_SOURCE, "Connect a primary Search Console listing.")
    if normalize_path_prefix(client.path_prefix):
        # Folder totals are synthesized from pages across listings, without a listing key.
        # They cannot establish verified coverage for the selected property.
        return _unavailable(names, GSC_SOURCE, "Verified Search Console totals for this folder are unavailable.")
    daily = {
        row.date: row for row in db.query(FactGscDaily.date, FactGscDaily.clicks, FactGscDaily.impressions)
        .filter(FactGscDaily.client_id == client.id, FactGscDaily.gsc_site_url == listing.strip(),
                FactGscDaily.date.between(previous_start, end))
    }

    def period(first: date, last: date):
        if last > closed_through:
            return {}, "Search Console has not had time to finalize this period."
        rows = [daily.get(first + timedelta(days=offset)) for offset in range(WINDOW_DAYS)]
        if any(row is None for row in rows):
            return {}, "Search Console is missing one or more days for the selected listing."
        return {name: int(sum(getattr(row, name) for row in rows)) for name in names}, None

    current, reason = period(start, end)
    previous, previous_reason = period(previous_start, start - timedelta(days=1))
    return {name: _metric(current.get(name), previous.get(name), GSC_SOURCE, reason, previous_reason) for name in names}


def _ga4_period(period: LeadSessionPeriod, leads_verified: bool) -> dict:
    measurements = period.all_channels
    visits_reason = None if period.visits is not None else UNVERIFIED_TRAFFIC
    if measurements is not None:
        lead_reason = None
    elif period.status in LEAD_REASONS:
        lead_reason = LEAD_REASONS[period.status]
    elif not leads_verified:
        lead_reason = "Confirm and reconcile lead events in GA4."
    else:
        lead_reason = "GA4 lead-session coverage is unverified for this period."
    rate_reason = "No visits in this period." if measurements is not None and not measurements.sessions else lead_reason
    return {
        "visits": (period.visits, visits_reason),
        "leads": (measurements.lead_sessions if measurements else None, lead_reason),
        "lead_rate": (round(measurements.lead_rate_pct, 2) if measurements and measurements.lead_rate_pct is not None else None, rate_reason),
        "paid_leads": (period.paid.lead_sessions if period.paid else None, lead_reason),
    }


def _ga4_periods(db: Session, client: Client, end: date, closed_through: date, *,
                 ga4_verified: bool, leads_verified: bool) -> dict:
    if not ga4_verified:
        return _unavailable(GA4_METRICS, GA4_SOURCE, "Confirm the GA4 property.")
    if not client.timezone:
        return _unavailable(GA4_METRICS, GA4_SOURCE, "Confirm the GA4 property timezone.")
    try:
        ZoneInfo(client.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return _unavailable(GA4_METRICS, GA4_SOURCE, "Confirm the GA4 property timezone.")
    measured = measure_pilot_leads(db, client, as_of=end, leads_verified=leads_verified)
    current = _ga4_period(measured.current, leads_verified)
    previous = _ga4_period(measured.previous, leads_verified)
    if end > closed_through:
        current = {name: (None, "GA4 has not had time to finalize this period.") for name in GA4_METRICS}
    if measured.previous.end_date > closed_through:
        previous = {name: (None, "GA4 has not had time to finalize this period.") for name in GA4_METRICS}
    return {name: _metric(current[name][0], previous[name][0], GA4_SOURCE, current[name][1], previous[name][1])
            for name in GA4_METRICS}


def report(
    db: Session,
    client: Client,
    as_of: date | None = None,
    *,
    google_verified: bool,
    leads_verified: bool,
    ga4_verified: bool = True,
) -> dict:
    """Return two fixed 28-day windows with separate verification for each metric."""
    now = datetime.now(ZoneInfo("UTC"))
    gsc_end = now.astimezone(ZoneInfo("America/Los_Angeles")).date() - timedelta(days=SOURCE_LAG_DAYS["gsc_pages"])
    try:
        property_zone = ZoneInfo(client.timezone or "UTC")
    except (ValueError, ZoneInfoNotFoundError):
        property_zone = ZoneInfo("UTC")
    ga4_end = now.astimezone(property_zone).date() - timedelta(days=SOURCE_LAG_DAYS["ga4"])
    end = as_of or min(gsc_end, ga4_end)
    if end < MIN_REPORT_END:
        raise ValueError("The report end date must be on or after January 1, 2000.")
    start = end - timedelta(days=WINDOW_DAYS - 1)
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=WINDOW_DAYS - 1)
    metrics = _gsc_periods(db, client, previous_start, start, end, gsc_end, google_verified)
    metrics.update(_ga4_periods(db, client, end, ga4_end, ga4_verified=ga4_verified, leads_verified=leads_verified))
    return {"start": str(start), "end": str(end), "previous_start": str(previous_start),
            "previous_end": str(previous_end), "metrics": metrics}
