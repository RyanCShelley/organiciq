"""Site health for v2: SEO health and GEO readiness, by month."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.client_scope import require_client
from app.core.db import get_db
from app.core.security import AuthUser, require_sma_staff
from app.llm_visibility.report import monthly_performance
from app.models.client import Client
from app.services import page_check, site_health

router = APIRouter(prefix="/v2/site-health", tags=["v2 site health"])


@router.get("")
def site_health_for_month(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    month: Annotated[str | None, Query(description="YYYY-MM; defaults to the month of the crawl held now")] = None,
    compare_to: Annotated[str | None, Query(description="YYYY-MM snapshot to compare against")] = None,
) -> dict:
    if month is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Month must look like 2026-10.")
    if compare_to is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", compare_to):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="compare_to must look like 2026-10.")
    chosen = month or site_health.default_month(db, client)
    data = site_health.for_month(db, client, chosen, compare_to=compare_to) if chosen else None
    if data is not None:
        data["ai_performance"] = monthly_performance(db, client, chosen)
    return {
        "month": chosen,
        "months": site_health.months(db, client),
        "crawls": site_health.crawls(db, client),
        "compare_to": compare_to,
        "data": data,
    }


class PageCheckIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


@router.post("/page-check")
def check_one_page(
    payload: PageCheckIn,
    client: Annotated[Client, Depends(require_client)],
    user: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Read one page of the client's site now, without crawling the rest, and keep what was found apart from the crawl."""
    try:
        return page_check.run(db, client, payload.url, user.email)
    except page_check.NotThisSite as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/page-check")
def page_check_for(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    url: Annotated[str, Query(min_length=1, max_length=2048)],
) -> dict:
    """The latest check kept for a page (null if it has not been checked)."""
    return {"check": page_check.stored(db, client, url)}


@router.get("/page-checks")
def page_checks(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """The pages checked lately, newest first."""
    return {"checks": page_check.recent(db, client)}
