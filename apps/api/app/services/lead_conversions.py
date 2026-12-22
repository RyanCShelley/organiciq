"""One definition of what counts as a lead.

The dashboard, the alerts, the engine's lead branch and the results loop all count
leads from the client's active lead conversion definitions. The baseline calculator
let somebody choose events of its own, so a locked baseline could count one set of
events while the home screen counted another. Locking now keeps the two together:
the events a baseline used become the client's lead conversions, and a difference
has to be agreed to in so many words.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.client import Client
from app.models.config import ConversionDefinition

LEAD = "lead"
ECOMMERCE_TYPES = ("ecommerce", "purchase", "order")
LEAD_OR_CALL_TYPES = ("lead", "call")


def active_lead_events(db: Session, client_id: UUID) -> list[str]:
    rows = (
        db.query(ConversionDefinition.event_name)
        .filter(
            ConversionDefinition.client_id == client_id,
            ConversionDefinition.active.is_(True),
            ConversionDefinition.conversion_type == LEAD,
        )
        .order_by(ConversionDefinition.event_name)
        .all()
    )
    return [row[0] for row in rows]


def active_non_engagement_events(db: Session, client_id: UUID) -> set[str]:
    rows = (
        db.query(ConversionDefinition.event_name)
        .filter(
            ConversionDefinition.client_id == client_id,
            ConversionDefinition.active.is_(True),
            ConversionDefinition.conversion_type != "engagement",
        )
        .all()
    )
    return {row[0] for row in rows}


def counted_from(business_model: str | None, definitions: list[tuple[str, str | None]]) -> list[str]:
    """The counted events from a client's active definitions as (event_name, conversion_type) pairs, in order.

    THE rule, shared by `active_conversion_events` and callers that load many clients' definitions at once.
    """
    rows = [(ev, (ct or "").lower()) for ev, ct in definitions if (ct or "").lower() != "engagement"]
    bm = (business_model or "").lower()
    if bm == "ecommerce":
        return [ev for ev, ct in rows if ct in ECOMMERCE_TYPES] or [ev for ev, ct in rows if ct in LEAD_OR_CALL_TYPES]
    if bm == "both":
        return [ev for ev, _ct in rows]
    return [ev for ev, ct in rows if ct in LEAD_OR_CALL_TYPES]


def active_conversion_events(db: Session, client: Client) -> list[str]:
    """Business-model-aware active conversion events (never engagement)."""
    rows = (
        db.query(ConversionDefinition.event_name, ConversionDefinition.conversion_type)
        .filter(
            ConversionDefinition.client_id == client.id,
            ConversionDefinition.active.is_(True),
            ConversionDefinition.conversion_type != "engagement",
        )
        .order_by(ConversionDefinition.event_name)
        .all()
    )
    return counted_from(client.business_model, [(ev, ct) for ev, ct in rows])


def counted_events(db: Session, client: Client | UUID) -> list[str]:
    """THE lead events: what every lead count, lead rate and lead goal in the app uses.

    Lead and call conversions; purchase types for ecommerce clients; both for clients that are both.
    Engagement events never count. Sum them with `lead_exclusions.not_excluded` so test leads stay out.
    """
    if not isinstance(client, Client):
        found = db.get(Client, client)
        return active_conversion_events(db, found) if found is not None else active_lead_events(db, client)
    return active_conversion_events(db, client)


def counted_event_labels(db: Session, client: Client) -> dict[str, str]:
    """`counted_events` with the name the team gave each, primary first."""
    names = set(counted_events(db, client))
    if not names:
        return {}
    rows = (
        db.query(ConversionDefinition.event_name, ConversionDefinition.conversion_name)
        .filter(ConversionDefinition.client_id == client.id, ConversionDefinition.active.is_(True), ConversionDefinition.event_name.in_(names))
        .order_by(ConversionDefinition.is_primary.desc(), ConversionDefinition.conversion_name)
        .all()
    )
    return {event: label for event, label in rows}


def engagement_events(db: Session, client_id: UUID) -> set[str]:
    """Events the team marked as engagement: they never count as a lead, whoever asks."""
    rows = db.query(ConversionDefinition.event_name).filter(
        ConversionDefinition.client_id == client_id, ConversionDefinition.conversion_type == "engagement"
    )
    return {row[0] for row in rows}


def diff(db: Session, client_id: UUID, events: list[str]) -> dict[str, list[str]]:
    """What making `events` the client's counted conversions would add, remove and leave.

    An event marked engagement is never added: it is listed under `engagement` instead.
    """
    engagement = engagement_events(db, client_id)
    asked = list(dict.fromkeys(name.strip() for name in events if name and name.strip()))
    wanted = [name for name in asked if name not in engagement]
    client = db.get(Client, client_id)
    current = (
        active_conversion_events(db, client)
        if client is not None
        else active_lead_events(db, client_id)
    )
    out = {
        "add": [name for name in wanted if name not in current],
        "remove": [name for name in current if name not in wanted],
        "keep": [name for name in wanted if name in current],
    }
    skipped = [name for name in asked if name in engagement]
    if skipped:
        out["engagement"] = skipped
    return out


def sync(db: Session, client_id: UUID, events: list[str]) -> dict[str, list[str]]:
    """Make `events` the client's active counted conversions.

    Nothing is deleted: a counted definition that drops out is switched off, so its
    history and name survive and it can be switched back on. Existing
    non-engagement types (`ecommerce`, `call`, etc.) keep their conversion_type;
    definitions outside the client's counted scope are left alone. Exactly one lead
    stays primary when lead definitions exist.

    An event the team marked engagement is never turned into a lead here: it stays
    engagement and is reported under `engagement`. Change its type in conversion
    settings if it really is a lead.
    """
    changes = diff(db, client_id, events)
    wanted = changes["add"] + changes["keep"]
    client = db.get(Client, client_id)
    bm = (client.business_model or "").lower() if client is not None else ""
    default_type = "ecommerce" if bm == "ecommerce" else LEAD
    existing = {
        row.event_name: row
        for row in db.query(ConversionDefinition).filter(ConversionDefinition.client_id == client_id)
    }
    for name in wanted:
        row = existing.get(name)
        if row is None:
            db.add(
                ConversionDefinition(
                    client_id=client_id,
                    event_name=name,
                    conversion_name=name,
                    conversion_type=default_type,
                    is_primary=False,
                    active=True,
                )
            )
        else:
            if not (row.conversion_type or "").strip():
                row.conversion_type = default_type
            row.active = True
    for name in changes["remove"]:
        row = existing[name]
        row.active = False
        row.is_primary = False
    db.flush()

    leads = [
        row
        for row in db.query(ConversionDefinition).filter(
            ConversionDefinition.client_id == client_id,
            ConversionDefinition.conversion_type == LEAD,
            ConversionDefinition.active.is_(True),
        )
    ]
    primaries = [row for row in leads if row.is_primary]
    if leads and not primaries:
        order = {name: index for index, name in enumerate(wanted)}
        sorted(leads, key=lambda row: order.get(row.event_name, 999))[0].is_primary = True
    for extra in primaries[1:]:
        extra.is_primary = False
    db.flush()
    return changes


def describe(changes: dict[str, list[str]]) -> str:
    parts = []
    if changes.get("engagement"):
        parts.append("leaves out " + ", ".join(changes["engagement"]) + " (engagement, never a lead)")
    if changes["add"]:
        parts.append("adds " + ", ".join(changes["add"]))
    if changes["remove"]:
        parts.append("switches off " + ", ".join(changes["remove"]))
    return " and ".join(parts) or "changes nothing"
