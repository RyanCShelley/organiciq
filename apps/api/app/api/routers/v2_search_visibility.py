"""Search visibility for v2: the watchlist's terms across Google, Bing and SE Ranking."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.client_scope import require_client
from app.core.db import get_db
from app.core.security import AuthUser, require_sma_staff
from app.models.client import Client
from app.services import google_updates, search_all, search_visibility, watch_suggestions

router = APIRouter(prefix="/v2/search-visibility", tags=["v2 search visibility"])

MAX_RANGE_DAYS = 800


def _range(start: date, end: date) -> None:
    if end < start or (end - start).days > MAX_RANGE_DAYS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose a start before the end, no more than about two years apart.")


@router.get("")
def search_visibility_report(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
    bucket: str | None = None,
) -> dict:
    _range(start, end)
    google_updates.refresh(db)
    report = search_visibility.build(db, client, start, end, bucket or None)
    # Every search the site showed for, whatever topic is picked: the watchlist narrows, this does not.
    report["all_search"] = search_all.build(db, client, start, end)
    return report


@router.get("/all-terms")
def search_visibility_all_terms(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
    engine: Annotated[str, Query(pattern="^(google|bing)$")] = "google",
    scope: Annotated[str, Query(pattern="^(all|brand|non_brand|watched|unwatched)$")] = "all",
    metric: Annotated[str, Query(pattern="^(clicks|impressions|terms|page_one)$")] = "terms",
) -> dict:
    """The searches behind one number on the all-search table."""
    _range(start, end)
    return search_all.terms_behind(db, client, start, end, engine=engine, scope=scope, metric=metric)


@router.get("/term")
def search_visibility_for_term(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
    term: Annotated[str, Query(min_length=1, max_length=400)],
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> dict:
    _range(start, end)
    return search_visibility.term_detail(db, client, term, start, end)


class SuggestionDecision(BaseModel):
    action: Literal["add", "swap", "skip"]
    bucket_id: UUID | None = None


@router.get("/suggestions")
def search_visibility_suggestions(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Unwatched searches worth watching, as last built. Reading never asks the model."""
    return watch_suggestions.listing(db, client)


@router.post("/suggestions/refresh")
def refresh_search_visibility_suggestions(
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return watch_suggestions.refresh(db, client)


@router.post("/suggestions/{suggestion_id}")
def decide_search_visibility_suggestion(
    suggestion_id: UUID,
    payload: SuggestionDecision,
    client: Annotated[Client, Depends(require_client)],
    _: Annotated[AuthUser, Depends(require_sma_staff)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    try:
        return watch_suggestions.decide(db, client, suggestion_id, payload.action, payload.bucket_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
