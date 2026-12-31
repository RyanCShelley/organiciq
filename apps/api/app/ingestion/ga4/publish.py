from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.urls import normalize_landing_page, normalize_path_prefix, url_in_scope
from app.ingestion.channels import classify_channel
from app.models.client import Client
from app.models.config import ChannelRule
from app.ingestion.ga4.fetch import LEAD_SESSIONS_BASIS
from app.models.ga4 import FactGa4Event, FactGa4Traffic, StagingGa4Event, StagingGa4Traffic
from app.models.job import SyncJob

UPSERT_BATCH_SIZE = 1000
STREAM_BATCH_SIZE = 20000
INSERT_BATCH_SIZE = 5000


def _chunked(items: Sequence[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


TRAFFIC_GRAIN = ("client_id", "date", "normalized_url", "channel", "session_source", "session_medium")
EVENT_GRAIN = TRAFFIC_GRAIN + ("event_name",)


def _merge_on_grain(
    payloads: list[dict[str, Any]], grain: tuple[str, ...], additive: tuple[str, ...]
) -> list[dict[str, Any]]:
    """
    Collapse rows that land on the same fact row, adding their measures.

    GA4 reports a landing page with and without a query string as different
    rows; normalizing the URL makes them one. Sent to Postgres as one upsert
    that is "ON CONFLICT DO UPDATE command cannot affect row a second time",
    which failed triple-m-outfitters' GA4 sync every day since the first such
    pair appeared, with the cause hidden behind a generic worker error.
    """
    merged: dict[tuple, dict[str, Any]] = {}
    for payload in payloads:
        key = tuple(payload[column] for column in grain)
        kept = merged.get(key)
        if kept is None:
            merged[key] = dict(payload)
            continue
        for column in additive:
            if payload[column] is None:
                continue
            kept[column] = payload[column] if kept[column] is None else kept[column] + payload[column]
    return list(merged.values())


def _rules(db: Session) -> list[ChannelRule]:
    return db.query(ChannelRule).filter(ChannelRule.active.is_(True)).order_by(ChannelRule.priority.asc(), ChannelRule.id.asc()).all()


def publish_ga4(db: Session, job: SyncJob) -> tuple[int, int]:
    rules = _rules(db)
    client_query = db.query(Client).filter(Client.id == job.client_id)
    approved = (job.params_json or {}).get("workspace_remeasure")
    if approved is not None:
        from app.services.workspace_remeasure import approved_scope_matches

        # Hold the client and property rows while replacing facts. Fetching can take
        # long enough for the owner to reconnect the property or change its scope.
        client = client_query.populate_existing().with_for_update(key_share=True).one()
        manifest = (job.params_json or {}).get("ga4_extract") or {}
        expected = {key: approved[key] for key in ("property", "path_prefix", "timezone", "start", "end")}
        expected["lead_events"] = approved["events"]
        if (any(key not in manifest or manifest[key] != value for key, value in expected.items())
                or not approved_scope_matches(db, job, lock_connection=True)):
            raise ValueError("The approved GA4 property, lead events or dates changed before saving")
    else:
        client = client_query.one()
    domain = client.domain
    # A client scoped to a folder shares its GA4 property with the parent
    # brand, so rows outside that folder are someone else's traffic.
    scope = normalize_path_prefix(client.path_prefix)
    # Stream only the columns used (not the raw JSON copy of every row) and compute the URL and channel once per
    # distinct value: 600,000 rows are a few thousand distinct landing pages and a handful of source/medium pairs.
    normalized_by_url: dict[str, tuple[str, bool]] = {}
    channel_by_pair: dict[tuple[str | None, str | None, str | None], str] = {}

    def locate(landing_page: str | None) -> tuple[str, bool]:
        raw_url = landing_page or ""
        hit = normalized_by_url.get(raw_url)
        if hit is None:
            normalized = normalize_landing_page(raw_url, domain)
            hit = normalized_by_url[raw_url] = (normalized, url_in_scope(normalized, scope))
        return hit

    def channel_of(source: str | None, medium: str | None, group: str | None) -> str:
        """GA4's default channel group decides (AI referrals split out); source/medium rules only fill in rows
        pulled before the channel group was requested."""
        key = (source, medium, group)
        if key not in channel_by_pair:
            channel_by_pair[key] = classify_channel(source, medium, rules, default_channel_group=group, paid_first=True)
        return channel_by_pair[key]

    traffic_payloads: list[dict[str, Any]] = []
    traffic_count = 0
    for row in (
        db.query(
            StagingGa4Traffic.date, StagingGa4Traffic.landing_page, StagingGa4Traffic.session_source, StagingGa4Traffic.session_medium,
            StagingGa4Traffic.sessions, StagingGa4Traffic.active_users, StagingGa4Traffic.views, StagingGa4Traffic.engaged_sessions,
            StagingGa4Traffic.engagement_seconds, StagingGa4Traffic.session_default_channel_group,
        )
        .filter(StagingGa4Traffic.job_id == job.id, StagingGa4Traffic.client_id == job.client_id, StagingGa4Traffic.report_basis == "legacy")
        .yield_per(STREAM_BATCH_SIZE)
    ):
        traffic_count += 1
        if row.date is None:
            continue
        normalized, in_scope = locate(row.landing_page)
        if not in_scope:
            continue
        traffic_payloads.append(
            {
                "client_id": job.client_id,
                "date": row.date,
                "raw_url": row.landing_page or "",
                "normalized_url": normalized,
                "session_source": row.session_source or "",
                "session_medium": row.session_medium or "",
                "channel": channel_of(row.session_source, row.session_medium, row.session_default_channel_group),
                "sessions": row.sessions or Decimal(0),
                "active_users": row.active_users or Decimal(0),
                "views": row.views or Decimal(0),
                "engaged_sessions": row.engaged_sessions,
                "engagement_seconds": row.engagement_seconds,
            }
        )

    event_payloads: list[dict[str, Any]] = []
    event_count = 0
    for row in (
        db.query(
            StagingGa4Event.date, StagingGa4Event.landing_page, StagingGa4Event.session_source, StagingGa4Event.session_medium,
            StagingGa4Event.event_name, StagingGa4Event.event_count, StagingGa4Event.session_default_channel_group,
        )
        .filter(StagingGa4Event.job_id == job.id, StagingGa4Event.client_id == job.client_id, StagingGa4Event.report_basis == "legacy")
        .yield_per(STREAM_BATCH_SIZE)
    ):
        event_count += 1
        if row.date is None or not row.event_name:
            continue
        normalized, in_scope = locate(row.landing_page)
        if not in_scope:
            continue
        event_payloads.append(
            {
                "client_id": job.client_id,
                "date": row.date,
                "raw_url": row.landing_page or "",
                "normalized_url": normalized,
                "session_source": row.session_source or "",
                "session_medium": row.session_medium or "",
                "channel": channel_of(row.session_source, row.session_medium, row.session_default_channel_group),
                "event_name": row.event_name,
                "event_count": row.event_count or 0,
            }
        )

    traffic_payloads = _merge_on_grain(
        traffic_payloads, TRAFFIC_GRAIN, ("sessions", "active_users", "views", "engaged_sessions", "engagement_seconds")
    )

    # Visits with a lead, from their own report on the same dimensions, land on the same fact row. Measured
    # (lead events were configured when this window was pulled): 0 where no visit had a lead. Not measured: NULL.
    manifest_lead_events = ((job.params_json or {}).get("ga4_extract") or {}).get("lead_events") or []
    lead_by_grain: dict[tuple, Decimal] = {}
    lead_count = 0
    for row in (
        db.query(StagingGa4Traffic.date, StagingGa4Traffic.landing_page, StagingGa4Traffic.session_source,
            StagingGa4Traffic.session_medium, StagingGa4Traffic.session_default_channel_group, StagingGa4Traffic.sessions)
        .filter(StagingGa4Traffic.job_id == job.id, StagingGa4Traffic.client_id == job.client_id,
            StagingGa4Traffic.report_basis == LEAD_SESSIONS_BASIS)
        .yield_per(STREAM_BATCH_SIZE)
    ):
        lead_count += 1
        if row.date is None:
            continue
        normalized, in_scope = locate(row.landing_page)
        if not in_scope:
            continue
        key = (job.client_id, row.date, normalized,
            channel_of(row.session_source, row.session_medium, row.session_default_channel_group),
            row.session_source or "", row.session_medium or "")
        lead_by_grain[key] = lead_by_grain.get(key, Decimal(0)) + (row.sessions or Decimal(0))
    mismatches = Counter()
    for payload in traffic_payloads:
        if not manifest_lead_events:
            payload["lead_sessions"] = None
            continue
        # Separate GA4 reports can disagree by a visit; a row never has more visits with a lead than visits.
        leads = lead_by_grain.pop(tuple(payload[c] for c in TRAFFIC_GRAIN), Decimal(0))
        if not 0 <= leads <= payload["sessions"]:
            mismatches[str(payload["date"])] += 1
        payload["lead_sessions"] = min(leads, payload["sessions"])
    event_payloads = _merge_on_grain(event_payloads, EVENT_GRAIN, ("event_count",))

    # Build and validate payloads before touching facts. A failed publication
    # rolls back the replacement and leaves the previous valid snapshot intact.
    for payload in [*traffic_payloads, *event_payloads]:
        if not job.start_date <= payload["date"] <= job.end_date:
            raise ValueError("GA4 row falls outside the requested job window")
    manifest = (job.params_json or {}).get("ga4_extract") or {}
    replace_window = (manifest.get("complete") is True
        and manifest.get("start") == job.start_date.isoformat()
        and manifest.get("end") == job.end_date.isoformat()
        and manifest.get("traffic_rows") == traffic_count
        and manifest.get("event_rows") == event_count
        and (manifest.get("lead_rows") or 0) == lead_count)
    if approved is not None and not replace_window:
        raise ValueError("The approved GA4 history pull was incomplete")
    for model, payloads, grain in ((FactGa4Traffic, traffic_payloads, TRAFFIC_GRAIN),
                                    (FactGa4Event, event_payloads, EVENT_GRAIN)):
        if replace_window:
            db.query(model).filter(model.client_id == job.client_id,
                model.date >= job.start_date, model.date <= job.end_date).delete(synchronize_session=False)
        else:
            # Channel is derived, not the identity of a source observation.
            natural = tuple(name for name in grain if name not in ("client_id", "channel"))
            keys = list({tuple(row[name] for name in natural) for row in payloads})
            for batch in _chunked(keys, UPSERT_BATCH_SIZE):
                db.query(model).filter(model.client_id == job.client_id,
                    tuple_(*(getattr(model, name) for name in natural)).in_(batch)
                ).delete(synchronize_session=False)

    # One statement, many parameter sets: it is compiled once. Passing each batch to .values() recompiled a
    # 1,000-row statement 600 times, a third of the whole publish.
    traffic_stmt = insert(FactGa4Traffic)
    traffic_stmt = traffic_stmt.on_conflict_do_update(
        constraint="uq_facts_ga4_traffic_grain",
        set_={
            "raw_url": traffic_stmt.excluded.raw_url,
            "sessions": traffic_stmt.excluded.sessions,
            "active_users": traffic_stmt.excluded.active_users,
            "views": traffic_stmt.excluded.views,
            "engaged_sessions": traffic_stmt.excluded.engaged_sessions,
            "engagement_seconds": traffic_stmt.excluded.engagement_seconds,
            "lead_sessions": traffic_stmt.excluded.lead_sessions,
        },
    )
    for batch in _chunked(traffic_payloads, INSERT_BATCH_SIZE):
        db.execute(traffic_stmt, batch)

    event_stmt = insert(FactGa4Event)
    event_stmt = event_stmt.on_conflict_do_update(
        constraint="uq_facts_ga4_events_grain",
        set_={"raw_url": event_stmt.excluded.raw_url, "event_count": event_stmt.excluded.event_count},
    )
    for batch in _chunked(event_payloads, INSERT_BATCH_SIZE):
        db.execute(event_stmt, batch)

    from app.ingestion.ga4.publish_native import publish_native_channels
    # Keep the proof in the same transaction as the facts. An unmatched
    # numerator or a capped count must not look like verified lead coverage.
    if manifest:
        mismatches.update(str(key[1]) for key in lead_by_grain)
        if mismatches:
            logging.getLogger(__name__).warning(
                "GA4 job %s has %d unmatched or capped lead rows across %d days",
                job.id, sum(mismatches.values()), len(mismatches),
            )
        job.params_json = {**job.params_json, "ga4_extract": {
            **manifest,
            "lead_mismatches": dict(mismatches),
            "traffic_dates": sorted({str(row["date"]) for row in traffic_payloads}),
            "lead_channel_version": "paid-first-v1",
            "lead_sessions_verified": (replace_window and bool(manifest_lead_events)
                                       and manifest.get("timezone") == client.timezone
                                       and manifest.get("path_prefix") == scope),
        }}
    native_traffic, native_events = publish_native_channels(db, job, client, rules)
    db.commit()
    return len(traffic_payloads) + native_traffic, len(event_payloads) + native_events
