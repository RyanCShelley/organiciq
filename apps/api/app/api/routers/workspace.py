"""Private owner pilot. Activation is independent of client setup and scheduling."""
import hashlib
import json
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import AuthUser, require_sma_admin
from app.core.settings import get_settings
from app.models.client import Client, ClientStatus
from app.models.consulting import ConsultingProfile
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.models.user import User
from app.models.workspace import WorkspaceClient, WorkspaceTurn
from app.services import lead_remeasure, workspace_chat, workspace_metrics, workspace_remeasure

DB = Annotated[Session, Depends(get_db)]


def owner(response: Response, user: Annotated[AuthUser, Depends(require_sma_admin)]):
    response.headers["Cache-Control"] = "private, no-store"
    if str(user.id) != get_settings().workspace_owner_id.strip():
        raise HTTPException(403, "Workspace is unavailable")
    return user


Owner = Annotated[AuthUser, Depends(owner)]
router = APIRouter(prefix="/v2/workspace", tags=["workspace"], dependencies=[Depends(owner)])


def _summary(client):
    return dict(id=str(client.id), name=client.client_name, slug=client.slug, domain=client.domain)


def _clients(db, user, enabled):
    activated = db.query(WorkspaceClient.client_id).filter_by(owner_id=user.id, hidden=False)
    condition = Client.id.in_(activated)
    return db.query(Client).filter(Client.status != ClientStatus.ARCHIVED,
                                   condition if enabled else ~condition).order_by(Client.client_name, Client.id)


@router.get("")
def index(db: DB, user: Owner):
    return dict(single_client=not get_settings().workspace_multiple_clients,
                clients=[_summary(c) for c in _clients(db, user, True)],
                total_usd=float(workspace_chat.spend(db, user.id)), cap_usd=get_settings().ask_monthly_cap_usd)


@router.get("/eligible")
def eligible(db: DB, user: Owner):
    return [_summary(c) for c in _clients(db, user, False)]


@router.post("/{client_id}/activate")
def activate(client_id: UUID, db: DB, user: Owner):
    # Serialize first activation across tabs, even if two different clients are selected.
    db.query(User.id).filter_by(id=user.id).with_for_update().one()
    client = db.query(Client).filter(Client.id == client_id, Client.status != ClientStatus.ARCHIVED).one_or_none()
    if not client:
        raise HTTPException(404, "Client unavailable")
    enabled = db.query(WorkspaceClient).filter_by(owner_id=user.id)
    state = enabled.filter_by(client_id=client.id).first()
    if state is None:
        if not get_settings().workspace_multiple_clients and enabled.first():
            raise HTTPException(409, "Additional clients are locked pending separation checks.")
        db.add(WorkspaceClient(owner_id=user.id, client_id=client.id))
    elif state.hidden:
        state.hidden = False
    db.commit()
    return _summary(client)


def _load(db, user, client_id, lock=False):
    q = db.query(WorkspaceClient).filter_by(owner_id=user.id, client_id=client_id, hidden=False)
    state = (q.with_for_update() if lock else q).one_or_none()
    client = db.get(Client, client_id) if state else None
    if not client or client.status == ClientStatus.ARCHIVED:
        raise HTTPException(404, "Folder unavailable")
    return state, client


@router.post("/{client_id}/deactivate")
def deactivate(client_id: UUID, db: DB, user: Owner):
    db.query(User.id).filter_by(id=user.id).with_for_update().one()
    state, _ = _load(db, user, client_id, lock=True)
    state.hidden = True  # Preserve the history approval guard and pilot slot.
    db.commit()
    return {"ok": True}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _checks(db, client, state):
    sources = {row.provider: row for row in db.query(Integration).filter_by(client_id=client.id)}
    profile = db.query(ConsultingProfile).filter_by(client_id=client.id).one_or_none()
    job = (db.query(SyncJob).filter_by(client_id=client.id, source="site_crawl")
           .order_by(SyncJob.created_at.desc()).first())
    completed = (job and job.status == SyncJobStatus.SUCCESSFUL and job.completed_at
                 and job.validation_status == ValidationStatus.PASSED)
    goal = str(client.monthly_lead_goal) if client.monthly_lead_goal is not None else None
    gsc, ga4 = sources.get(IntegrationProvider.GSC), sources.get(IntegrationProvider.GA4)
    checks = dict(
        google=gsc.external_property_id if gsc else None,
        ga4=ga4.external_property_id if ga4 else None,
        events=workspace_remeasure.current_events(db, client),
        crawl=str(job.completed_at.date()) if completed else None,
        profile=dict(goal=goal or (profile.goals if profile else None),
                     customer=profile.audiences if profile else None,
                     voice=client.style_notes or (profile.editorial_rules if profile else None),
                     competitors=client.competitor_domains or []))
    scope = [str(client.id), client.domain, client.path_prefix, client.timezone]
    proof = {key: _digest([scope, value]) for key, value in checks.items() if value}
    for key, source in (("google", gsc), ("ga4", ga4)):
        if not source or source.connection_status != ConnectionStatus.CONNECTED:
            proof.pop(key, None)
    if not all(checks["profile"].values()):
        proof.pop("profile", None)
    if "ga4" not in proof or lead_remeasure.in_progress(db, client) or workspace_remeasure.history_unverified(db, client):
        proof.pop("events", None)
    elif "events" in proof:
        proof["events"] = _digest([proof["ga4"], proof["events"], lead_remeasure.events_to_measure(db, client)])
    confirmed = [key for key, value in proof.items() if state.confirmations.get(key) == value]
    return checks, proof, confirmed, _digest([checks, proof, state.confirmations])


def _folder(db, client, state, as_of):
    if as_of and as_of < workspace_metrics.MIN_REPORT_END:
        raise HTTPException(422, "Choose a reporting date from 2000 onward.")
    checks, _, confirmed, revision = _checks(db, client, state)
    report = workspace_metrics.report(
        db, client, as_of, google_verified="google" in confirmed, ga4_verified="ga4" in confirmed,
        leads_verified="events" in confirmed and "ga4" in confirmed)
    return dict(client=_summary(client), checks=checks, confirmed=confirmed, revision=revision, report=report)


@router.get("/{client_id}")
def folder(client_id: UUID, db: DB, user: Owner, as_of: date | None = None):
    state, client = _load(db, user, client_id)
    history = (db.query(WorkspaceTurn).filter_by(client_id=client.id, owner_id=user.id)
               .filter(WorkspaceTurn.answer.isnot(None)).order_by(WorkspaceTurn.created_at.desc()).limit(30).all())
    data = _folder(db, client, state, as_of)
    comparison = workspace_metrics.report(db, client, date.fromisoformat(data["report"]["end"]),
        google_verified=True, leads_verified=not workspace_remeasure.history_unverified(db, client))
    return {**data, "comparison": comparison,
            "used_usd": float(workspace_chat.spend(db, user.id, client.id)),
            "history": [dict(question=t.question, answer=t.answer) for t in reversed(history)]}


class Check(BaseModel):
    as_of: date = Field(ge=workspace_metrics.MIN_REPORT_END)
    confirmed: list[Literal["google", "ga4", "events", "crawl", "profile"]]
    revision: str


@router.post("/{client_id}/check")
def check(client_id: UUID, payload: Check, db: DB, user: Owner):
    state, client = _load(db, user, client_id, lock=True)
    _, proof, _, revision = _checks(db, client, state)
    if payload.revision != revision:
        raise HTTPException(409, "Client details changed. Reopen the check.")
    if set(payload.confirmed) - proof.keys() or ("events" in payload.confirmed and "ga4" not in payload.confirmed):
        raise HTTPException(409, "Leave incomplete items unchecked. Confirm GA4 before verifying lead events.")
    state.confirmations = {**{k: proof[k] for k in payload.confirmed},
                           "_reviewed_at": datetime.now(timezone.utc).isoformat(),
                           "_through": payload.as_of.isoformat()}
    db.commit()
    return {"confirmed": payload.confirmed}


class Events(BaseModel):
    events: list[str] = Field(min_length=1, max_length=100)


class Approval(Events):
    token: str


@router.post("/{client_id}/preview")
def preview(client_id: UUID, payload: Events, db: DB, user: Owner):
    _, client = _load(db, user, client_id)
    return workspace_remeasure.preview(db, client, payload.events)


@router.post("/{client_id}/confirm")
def confirm(client_id: UUID, payload: Approval, db: DB, user: Owner):
    state, client = _load(db, user, client_id, lock=True)
    state.confirmations = {k: v for k, v in state.confirmations.items() if k != "events"}
    return workspace_remeasure.confirm(db, client, payload.events, payload.token)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1500)
    as_of: date | None = None


@router.post("/{client_id}/chat")
def chat(client_id: UUID, payload: Question, db: DB, user: Owner):
    state, client = _load(db, user, client_id, lock=True)
    data = _folder(db, client, state, payload.as_of)
    return workspace_chat.respond(db, state, data, payload.question)
