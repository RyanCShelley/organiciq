"""One page read on demand, kept apart from the site crawl.

The crawl is a dated picture of the whole site and a month's scores are worked out from it, so a page read today is
not added to it. The latest check of each page is kept here with when it was read and by whom.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class PageCheck(Base):
    __tablename__ = "page_checks"
    __table_args__ = (
        UniqueConstraint("client_id", "normalized_url", name="uq_page_checks_client_url"),
        Index("ix_page_checks_client_checked", "client_id", "checked_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    raw_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    checked_on: Mapped[date] = mapped_column(Date, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    checked_by: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    #: False when the host turned our reader away or the page could not be fetched: nothing below was read.
    was_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The columns below repeat the main readings so they can be asked about; null means not known, never "no".
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    indexable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    word_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    in_sitemap: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Everything the screen shows: the checks, the facts, the markup found and what is not known yet.
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
