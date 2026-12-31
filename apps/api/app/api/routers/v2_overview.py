from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.client_scope import require_client
from app.core.db import get_db
from app.core.security import AuthUser, require_sma_staff
from app.models.client import Client
from app.schemas.v2_overview import ClientsOverviewOut
from app.services.clients_overview import build_clients_overview
from app.services.pilot_lead_measurement import PilotLeadMeasurement, measure_pilot_leads

router = APIRouter(prefix="/v2/clients", tags=["v2 overview"])


@router.get("/overview", response_model=ClientsOverviewOut)
def get_clients_overview(
    user: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    as_of: date | None = Query(default=None, ge=date(2000, 1, 1)),
) -> ClientsOverviewOut:
    return build_clients_overview(db, user, as_of=as_of)


@router.get("/overview/lead-measurement", response_model=PilotLeadMeasurement)
def get_pilot_lead_measurement(
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    client: Annotated[Client, Depends(require_client)],
    db: Annotated[Session, Depends(get_db)],
    as_of: date | None = Query(default=None, ge=date(2000, 1, 1)),
) -> PilotLeadMeasurement:
    try:
        today = datetime.now(ZoneInfo(client.timezone or "")).date()
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(status_code=422, detail="Correct the client timezone before measuring leads") from None
    if as_of is not None and as_of >= today:
        raise HTTPException(status_code=422, detail="as_of must be a completed day in the client's timezone")
    return measure_pilot_leads(db, client, as_of=as_of or today - timedelta(days=1),
                               latest=as_of is None)
