import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.config import OrganicChannel


class StagingGa4Traffic(Base):
    __tablename__ = "staging_ga4_traffic"
    __table_args__ = (Index("ix_staging_ga4_traffic_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    landing_page: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    session_medium: Mapped[str | None] = mapped_column(String(255), nullable=True)
    session_default_channel_group: Mapped[str | None] = mapped_column(String(100), nullable=True)
    report_basis: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy", server_default="legacy")
    sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    active_users: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    views: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    engaged_sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    engagement_seconds: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingGa4Event(Base):
    __tablename__ = "staging_ga4_events"
    __table_args__ = (Index("ix_staging_ga4_events_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    landing_page: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    session_medium: Mapped[str | None] = mapped_column(String(255), nullable=True)
    session_default_channel_group: Mapped[str | None] = mapped_column(String(100), nullable=True)
    report_basis: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy", server_default="legacy")
    event_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FactGa4Traffic(Base):
    __tablename__ = "facts_ga4_traffic"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "date",
            "normalized_url",
            "channel",
            "session_source",
            "session_medium",
            name="uq_facts_ga4_traffic_grain",
        ),
        Index("ix_facts_ga4_traffic_client_date", "client_id", "date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    raw_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    session_source: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    session_medium: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    channel: Mapped[OrganicChannel] = mapped_column(
        Enum(OrganicChannel, name="organic_channel", values_callable=lambda x: [e.value for e in x], create_type=False),
        nullable=False,
    )
    sessions: Mapped[Decimal] = mapped_column(Numeric, nullable=False, default=0)
    active_users: Mapped[Decimal] = mapped_column(Numeric, nullable=False, default=0)
    views: Mapped[Decimal] = mapped_column(Numeric, nullable=False, default=0)
    # NULL until a GA4 sync that includes engagedSessions — used for bounce rate.
    # Seconds of engaged time summed over the sessions (GA4 userEngagementDuration). NULL until a pull that includes it.
    engagement_seconds: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    engaged_sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    # Visits in this row with at least one lead event (lead_conversions.counted_events), as GA4 counts them:
    # a visit with two form fills is one. NULL = not measured (pulled before this existed, or no lead events).
    # Every lead rate in the app is sum(lead_sessions) / sum(sessions) over the same rows.
    lead_sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactGa4Event(Base):
    __tablename__ = "facts_ga4_events"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "date",
            "normalized_url",
            "channel",
            "session_source",
            "session_medium",
            "event_name",
            name="uq_facts_ga4_events_grain",
        ),
        Index("ix_facts_ga4_events_client_date", "client_id", "date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    raw_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    session_source: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    session_medium: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    channel: Mapped[OrganicChannel] = mapped_column(
        Enum(OrganicChannel, name="organic_channel", values_callable=lambda x: [e.value for e in x], create_type=False),
        nullable=False,
    )
    event_name: Mapped[str] = mapped_column(String(255), nullable=False)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Ga4LeadMeasurement(Base):
    """Exact-period provider measurement, versioned by its selected-lead scope."""
    __tablename__ = "ga4_lead_measurements"
    __table_args__ = (UniqueConstraint("client_id", "start_date", "end_date", "definition_key", name="uq_ga4_lead_measurement_scope"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False, index=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    definition_key: Mapped[str] = mapped_column(String(64), nullable=False)
    measurement: Mapped[dict] = mapped_column(JSONB, nullable=False)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Ga4NativeChannelObservation(Base):
    """Separate GA4 channel report grain; never replaces frozen baseline inputs."""
    __tablename__ = "ga4_native_channel_observations"
    __table_args__ = (
        UniqueConstraint("client_id", "date", "normalized_url", "session_source", "session_medium", "session_default_channel_group", "event_name", name="uq_ga4_native_channel_grain"),
        Index("ix_ga4_native_channel_client_date", "client_id", "date"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    raw_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    session_source: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    session_medium: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    session_default_channel_group: Mapped[str] = mapped_column(String(100), nullable=False)
    channel: Mapped[OrganicChannel] = mapped_column(Enum(OrganicChannel, name="organic_channel", values_callable=lambda x: [e.value for e in x], create_type=False), nullable=False)
    event_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    active_users: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    views: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    engaged_sessions: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    event_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channel_rule_version: Mapped[str] = mapped_column(String(32), nullable=False, default="ga4-native-v1", server_default="ga4-native-v1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
