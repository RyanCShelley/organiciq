"""Terms worth watching instead: real searches the site shows for that are not on the watchlist.

The numbers pick the candidates; a model writes the reason, the topic it belongs in, and whether it could replace a
watched term that no longer shows anywhere. One row per client and search, so a skipped term stays skipped.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class WatchSuggestion(Base):
    __tablename__ = "watch_suggestions"
    __table_args__ = (UniqueConstraint("client_id", "term_key", name="uq_watch_suggestion_term"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    term: Mapped[str] = mapped_column(String(400), nullable=False)
    term_key: Mapped[str] = mapped_column(String(400), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    #: "ai" when a model wrote the reason and topic, "numbers" when it could not be asked.
    written_by: Mapped[str] = mapped_column(String(16), nullable=False, default="numbers")
    bucket_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    #: A watched term with no impressions that this one could take the place of.
    swap_keyword: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: {"google": {impressions, clicks, position} | null, "bing": ... | null, "page": url | null, "from", "to"}
    numbers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    #: open, added, swapped or skipped.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
