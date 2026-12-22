"""Shared, exact-period session conversion measurement for dashboard and engine."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.dialects.postgresql import insert
from app.models.ga4 import Ga4LeadMeasurement
from app.models.integration import Integration, IntegrationProvider
from app.ingestion.google_credentials import access_token_for_client, client_has_google_credentials
from app.ingestion.ga4.lead_sessions import fetch_lead_session_measurement


def session_lead_measurement(db, client, start, end):
    from app.services.lead_conversions import counted_events

    names = sorted(set(counted_events(db, client)))
    empty = {"basis": "sessions_with_selected_lead_event", "period": [start.isoformat(), end.isoformat()],
        "lead_events": names, "sessions": None, "lead_sessions": None, "conversion_rate_pct": None,
        "channel_scope": "all_channels", "path_scope": client.path_prefix}
    if not names:
        return {**empty, "status": "not_configured"}
    integration = db.query(Integration).filter_by(client_id=client.id, provider=IntegrationProvider.GA4).one_or_none()
    if not integration or not integration.external_property_id:
        return {**empty, "status": "unavailable", "reason": "No GA4 property selected"}
    definition = {"version": 1, "property": integration.external_property_id, "lead_events": names,
        "path_scope": client.path_prefix, "channel_scope": "all_channels", "timezone": client.timezone, "domain": client.domain}
    key = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
    snapshot = db.query(Ga4LeadMeasurement).filter_by(client_id=client.id, start_date=start, end_date=end, definition_key=key).one_or_none()
    now = datetime.now(timezone.utc)
    if snapshot and now - snapshot.measured_at < timedelta(hours=24) and (
        not integration.last_successful_sync or snapshot.measured_at >= integration.last_successful_sync
    ):
        return {**snapshot.measurement, "measured_at": snapshot.measured_at.isoformat()}
    if not client_has_google_credentials(db, client.id):
        return {**empty, "status": "unavailable", "reason": "GA4 session conversion measurement is not available"}
    try:
        measurement = fetch_lead_session_measurement(access_token=access_token_for_client(db, client.id),
            property_id=integration.external_property_id, start_date=start, end_date=end,
            lead_events=names, path_prefix=client.path_prefix)
    except Exception:
        # Failed refreshes never become a measured zero or reuse an expired rate.
        return {**empty, "status": "unavailable", "reason": "GA4 session conversion measurement could not be verified; retry after checking the connection"}
    measurement = {**measurement, "property": integration.external_property_id, "definition_key": key}
    db.execute(insert(Ga4LeadMeasurement).values(client_id=client.id, start_date=start, end_date=end,
        definition_key=key, measurement=measurement, measured_at=now).on_conflict_do_update(
            constraint="uq_ga4_lead_measurement_scope", set_={"measurement": measurement, "measured_at": now}))
    db.flush()
    if snapshot is not None:
        db.expire(snapshot)
    return {**measurement, "measured_at": now.isoformat()}


def _excluded(rule, row) -> bool:
    """Whether a lead exclusion rule covers a lead-session row. A sessions report has no event
    name, so a rule's event condition cannot be checked here: its other conditions decide, which
    can drop a visit that also had another lead. Rules on an event alone are applied up front."""
    from datetime import date as _date

    checked = False
    if rule.url_pattern:
        pattern = rule.url_pattern.strip()
        hit = row["normalized_url"].startswith(pattern[:-1]) if pattern.endswith("*") else row["normalized_url"] == pattern
        if not hit:
            return False
        checked = True
    if rule.session_source:
        if row["source"] != rule.session_source:
            return False
        checked = True
    day = _date.fromisoformat(row["date"])
    if rule.date_from and day < rule.date_from:
        return False
    if rule.date_to and day > rule.date_to:
        return False
    return checked or bool(rule.date_from or rule.date_to)


def lead_sessions_by_page(db, client, start, end, channel=None):
    """Visits with a lead per landing page (all channels, or one): THE page lead rate's numerator.

    Same lead events and exclusions as every other lead number, the same landing-page
    normalisation and channel classification as stored GA4 rows, so it divides cleanly by
    the stored sessions for the page. Cached for a day per definition, like the site-wide rate.
    Returns {"status": "measured", "by_page": {url: visits}} or a status with a reason.
    """
    from app.core.urls import normalize_landing_page, normalize_path_prefix, url_in_scope
    from app.ingestion.channels import classify_channel
    from app.ingestion.ga4.lead_sessions import fetch_lead_sessions_by_landing_page
    from app.models.config import LeadExclusion
    from app.models.config import ChannelRule
    from app.services.lead_conversions import counted_events

    rules = list(db.query(LeadExclusion).filter(LeadExclusion.client_id == client.id))
    event_only = [r for r in rules if r.event_name and not (r.url_pattern or r.session_source or r.date_from or r.date_to)]
    whole_event = {r.event_name for r in event_only}
    row_rules = [r for r in rules if r not in event_only]
    names = sorted(set(counted_events(db, client)) - whole_event)
    base = {"basis": "sessions_with_selected_lead_event_by_landing_page", "lead_events": names, "channel": getattr(channel, "value", channel) or "all_channels",
        "period": [start.isoformat(), end.isoformat()]}
    if not names:
        return {**base, "status": "not_configured", "by_page": {}}
    integration = db.query(Integration).filter_by(client_id=client.id, provider=IntegrationProvider.GA4).one_or_none()
    if not integration or not integration.external_property_id:
        return {**base, "status": "unavailable", "reason": "No GA4 property selected", "by_page": {}}
    definition = {"version": 1, **base, "property": integration.external_property_id, "path_scope": client.path_prefix,
        "domain": client.domain, "exclusions": sorted(
            json.dumps([r.url_pattern, r.event_name, r.session_source, str(r.date_from), str(r.date_to)]) for r in rules)}
    key = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
    snapshot = db.query(Ga4LeadMeasurement).filter_by(client_id=client.id, start_date=start, end_date=end, definition_key=key).one_or_none()
    now = datetime.now(timezone.utc)
    if snapshot and now - snapshot.measured_at < timedelta(hours=24) and (
        not integration.last_successful_sync or snapshot.measured_at >= integration.last_successful_sync
    ):
        return snapshot.measurement
    if not client_has_google_credentials(db, client.id):
        return {**base, "status": "unavailable", "reason": "GA4 is not connected", "by_page": {}}
    try:
        rows = fetch_lead_sessions_by_landing_page(access_token=access_token_for_client(db, client.id),
            property_id=integration.external_property_id, start_date=start, end_date=end,
            lead_events=names, path_prefix=client.path_prefix)
    except Exception:
        return {**base, "status": "unavailable", "reason": "GA4 could not be read for visits with a lead; try again later", "by_page": {}}
    channel_rules = db.query(ChannelRule).filter(ChannelRule.active.is_(True)).order_by(ChannelRule.priority.asc(), ChannelRule.id.asc()).all()
    scope = normalize_path_prefix(client.path_prefix)
    by_page: dict[str, int] = {}
    for row in rows:
        url = normalize_landing_page(row["landing_page"] or "", client.domain)
        if not url_in_scope(url, scope):
            continue
        if channel is not None and classify_channel(row["source"], row["medium"], channel_rules, default_channel_group=row["channel_group"]) != channel:
            continue
        row = {**row, "normalized_url": url}
        if any(_excluded(r, row) for r in row_rules):
            continue
        by_page[url] = by_page.get(url, 0) + row["sessions"]
    measurement = {**base, "status": "measured", "by_page": by_page, "measured_at": now.isoformat()}
    db.execute(insert(Ga4LeadMeasurement).values(client_id=client.id, start_date=start, end_date=end,
        definition_key=key, measurement=measurement, measured_at=now).on_conflict_do_update(
            constraint="uq_ga4_lead_measurement_scope", set_={"measurement": measurement, "measured_at": now}))
    db.flush()
    if snapshot is not None:
        db.expire(snapshot)
    return measurement
