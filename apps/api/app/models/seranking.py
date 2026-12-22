import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StagingSerKeyword(Base):
    __tablename__ = "staging_ser_keywords"
    __table_args__ = (Index("ix_staging_ser_keywords_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    site_engine_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    keyword_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    keyword: Mapped[str | None] = mapped_column(Text, nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerPosition(Base):
    __tablename__ = "staging_ser_positions"
    __table_args__ = (Index("ix_staging_ser_positions_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    site_engine_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    keyword_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    keyword: Mapped[str | None] = mapped_column(Text, nullable=True)
    position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    position_change: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ranking_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerCompetitor(Base):
    __tablename__ = "staging_ser_competitors"
    __table_args__ = (Index("ix_staging_ser_competitors_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    site_engine_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    competitor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    metric_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerSiteSummary(Base):
    __tablename__ = "staging_ser_site_summary"
    __table_args__ = (Index("ix_staging_ser_site_summary_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    metric_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    visibility_percent: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    top5: Mapped[int | None] = mapped_column(Integer, nullable=True)
    top10: Mapped[int | None] = mapped_column(Integer, nullable=True)
    top30: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FactSerSiteSummary(Base):
    __tablename__ = "facts_ser_site_summary"
    __table_args__ = (
        UniqueConstraint("client_id", "metric_date", name="uq_facts_ser_site_summary_grain"),
        Index("ix_facts_ser_site_summary_client_date", "client_id", "metric_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    visibility_percent: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    top5: Mapped[int | None] = mapped_column(Integer, nullable=True)
    top10: Mapped[int | None] = mapped_column(Integer, nullable=True)
    top30: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerKeyword(Base):
    __tablename__ = "facts_ser_keywords"
    __table_args__ = (
        UniqueConstraint("client_id", "site_engine_id", "keyword_id", name="uq_facts_ser_keywords_grain"),
        Index("ix_facts_ser_keywords_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    site_engine_id: Mapped[str] = mapped_column(String(64), nullable=False)
    keyword_id: Mapped[str] = mapped_column(String(64), nullable=False)
    keyword: Mapped[str] = mapped_column(Text, nullable=False)
    is_tracked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    current_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    previous_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ranking_change: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    earned_serp_features: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    ranking_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    topic_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("topics.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerRanking(Base):
    __tablename__ = "facts_ser_rankings"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "date",
            "site_engine_id",
            "keyword_id",
            name="uq_facts_ser_rankings_grain",
        ),
        Index("ix_facts_ser_rankings_client_date", "client_id", "date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    site_engine_id: Mapped[str] = mapped_column(String(64), nullable=False)
    keyword_id: Mapped[str] = mapped_column(String(64), nullable=False)
    keyword: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    position_change: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ranking_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerCompetitor(Base):
    __tablename__ = "facts_ser_competitors"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "site_engine_id",
            "competitor_id",
            name="uq_facts_ser_competitors_grain",
        ),
        Index("ix_facts_ser_competitors_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    site_engine_id: Mapped[str] = mapped_column(String(64), nullable=False)
    competitor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    metric_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


#: The staged competitor row that carries the client's own site, published to facts_ser_own_visibility.
OWN_SITE_COMPETITOR_ID = "__own_site__"


class FactSerOwnVisibility(Base):
    """The client's own search visibility, read from the same SE Ranking payload as its competitors' (per engine and date).

    `/project-management/competitors/metrics` lists every domain in the top 10 for the project's tracked keywords with
    its visibility. Reading the client's own domain from that list puts it on the competitors' scale and engine, so
    "you vs competitors" compares like with like. The project summary (facts_ser_site_summary) is a different
    calculation with no engine, so it is never compared with competitor rows. When the payload has rows but not the
    client's domain, the site is in no top 10 that day and its visibility is 0, as for a competitor.
    """

    __tablename__ = "facts_ser_own_visibility"
    __table_args__ = (
        UniqueConstraint("client_id", "site_engine_id", "metric_date", name="uq_facts_ser_own_visibility_grain"),
        Index("ix_facts_ser_own_visibility_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    site_engine_id: Mapped[str] = mapped_column(String(64), nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    domain: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class StagingSerAiPrompt(Base):
    __tablename__ = "staging_ser_ai_prompts"
    __table_args__ = (Index("ix_staging_ser_ai_prompts_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    llm_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_llm_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    engine: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    search_volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    search_intent: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerAiCheck(Base):
    __tablename__ = "staging_ser_ai_checks"
    __table_args__ = (Index("ix_staging_ser_ai_checks_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    llm_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    url_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    urls_count: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mentions_count: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    organic_overlap_percent: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerAiPresence(Base):
    __tablename__ = "staging_ser_ai_presence"
    __table_args__ = (Index("ix_staging_ser_ai_presence_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    metric_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_market: Mapped[str | None] = mapped_column(String(8), nullable=True)
    target_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    brand_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    brand_presence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    link_presence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overall_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StagingSerAiTrackerStats(Base):
    __tablename__ = "staging_ser_ai_tracker_stats"
    __table_args__ = (Index("ix_staging_ser_ai_tracker_stats_job", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sync_jobs.id"), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    metric_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    prompts_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mention_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    link_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_top3_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    link_top3_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FactSerAiPrompt(Base):
    __tablename__ = "facts_ser_ai_prompts"
    __table_args__ = (
        UniqueConstraint("client_id", "llm_id", "prompt_id", name="uq_facts_ser_ai_prompts_grain"),
        Index("ix_facts_ser_ai_prompts_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    llm_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_llm_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    engine: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    search_volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    search_intent: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    url_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    url_position_change: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_position_change: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    brand_mentioned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    brand_cited: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    citation_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_visibility: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ai_sov: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    checked_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    topic_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("topics.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerAiCheck(Base):
    __tablename__ = "facts_ser_ai_checks"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "date",
            "llm_id",
            "prompt_id",
            name="uq_facts_ser_ai_checks_grain",
        ),
        Index("ix_facts_ser_ai_checks_client_date", "client_id", "date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    llm_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    url_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    urls_count: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mentions_count: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    organic_overlap_percent: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    brand_mentioned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    brand_cited: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerAiTrackerStats(Base):
    __tablename__ = "facts_ser_ai_tracker_stats"
    __table_args__ = (
        UniqueConstraint("client_id", "metric_date", name="uq_facts_ser_ai_tracker_stats_grain"),
        Index("ix_facts_ser_ai_tracker_stats_client_date", "client_id", "metric_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    prompts_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mention_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    link_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    mention_top3_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    link_top3_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerAiPresence(Base):
    __tablename__ = "facts_ser_ai_presence"
    __table_args__ = (
        UniqueConstraint("client_id", "metric_date", name="uq_facts_ser_ai_presence_grain"),
        Index("ix_facts_ser_ai_presence_client_date", "client_id", "metric_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_market: Mapped[str | None] = mapped_column(String(8), nullable=True)
    target_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    brand_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    brand_presence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    link_presence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overall_presence_pct: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerDomainKeyword(Base):
    """
    Organic keywords the domain ranks for, from SE Ranking Domain Analysis.

    Distinct from FactSerKeyword, which is the *tracked* watch list. This is the
    wider universe the domain already ranks for; the untracked set is the
    difference between the two, computed at read time so adding a keyword to
    tracking updates the list without re-spending credits.
    """

    __tablename__ = "facts_ser_domain_keywords"
    __table_args__ = (
        UniqueConstraint("client_id", "keyword", name="uq_facts_ser_domain_keywords_grain"),
        Index("ix_facts_ser_domain_keywords_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    keyword: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    previous_position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    difficulty: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    cpc: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    traffic: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ranking_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    serp_features: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerCompetitorKeyword(Base):
    """A keyword a competitor ranks for, from SE Ranking Domain Analysis.

    Pulled for the few closest competitors a month. Volume and difficulty come
    with the row, so a term found here needs no separate pricing.
    """

    __tablename__ = "facts_ser_competitor_keywords"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "competitor_domain", "keyword", name="uq_ser_competitor_keywords_grain"
        ),
        Index("ix_ser_competitor_keywords_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    competitor_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    keyword: Mapped[str] = mapped_column(String(512), nullable=False)
    position: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    difficulty: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    cpc: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    ranking_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FactSerAiSearchPrompt(Base):
    """
    Prompts a target appears in, from SE Ranking's AI Search API.

    Distinct from FactSerAiPrompt, which is the prompts *tracked* in the SE
    Ranking project. This is the wider set the brand actually shows up for; the
    untracked ones are the difference, computed at read time.

    Expensive to populate — 200 credits per returned prompt — so rows are kept
    per engine and only replaced when that engine is re-run.
    """

    __tablename__ = "facts_ser_ai_search_prompts"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "engine", "prompt", name="uq_facts_ser_ai_search_prompts_grain"
        ),
        Index("ix_facts_ser_ai_search_prompts_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    engine: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    # SE Ranking's appearance type, e.g. Link or Brand.
    appearance_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer_links: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    snapshot_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerBacklinkPage(Base):
    """Backlink and referring-domain counts for one page.

    Stored per page rather than per site because the questions that need it are
    page-level: is this 404 worth reclaiming, which donor has the authority to
    lend, did a PR push land on this URL.

    `first_seen` is kept so a new referring domain can be read as an event. A
    count only says how many links exist; the date says when one arrived, which
    is what makes a PR push measurable rather than merely visible.
    """

    __tablename__ = "facts_ser_backlink_pages"
    __table_args__ = (
        UniqueConstraint("client_id", "normalized_url", name="uq_ser_backlink_pages_grain"),
        Index("ix_ser_backlink_pages_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    normalized_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    raw_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    backlinks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    refdomains: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dofollow_backlinks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    nofollow_backlinks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_visited: Mapped[date | None] = mapped_column(Date, nullable=True)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerKeywordMetric(Base):
    """Market data for a keyword, whether or not the client ranks for it.

    The rank tracker knows what position a term holds; the domain-keywords
    fact only covers terms the domain already ranks for. Neither can say how
    hard a term the client has *no* page for would be to win, which is the
    question behind every "nothing ranks for this" finding.
    """

    __tablename__ = "facts_ser_keyword_metrics"
    __table_args__ = (
        UniqueConstraint("client_id", "keyword", "source", name="uq_ser_keyword_metrics_grain"),
        Index("ix_ser_keyword_metrics_client", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    keyword: Mapped[str] = mapped_column(String(512), nullable=False)
    #: Regional database the numbers came from, e.g. "us".
    source: Mapped[str] = mapped_column(String(8), nullable=False, default="us")
    volume: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    difficulty: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    cpc: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    competition: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    intents: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    #: False when SE Ranking has no data for the term, which is itself an
    #: answer — a keyword nobody searches is not an opportunity.
    data_found: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fetched_at: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FactSerpFeature(Base):
    """Every element on a query's SERP, held or not.

    Distinct from `FactSerKeyword.earned_serp_features`, which is what the
    client won. T-2 fires on a feature present that the client does *not*
    hold, so the difference between the two is the whole finding.

    Dated: a SERP changes, and an action judged in November should be
    readable against the SERP that was there when it was prescribed.
    """

    __tablename__ = "facts_serp_features"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "pulled_on", "keyword", "location_code",
            name="uq_facts_serp_features_grain",
        ),
        Index("ix_facts_serp_features_client_keyword", "client_id", "keyword"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False
    )
    pulled_on: Mapped[date] = mapped_column(Date, nullable=False)
    keyword: Mapped[str] = mapped_column(Text, nullable=False)
    location_code: Mapped[int] = mapped_column(Integer, nullable=False, default=2840)
    item_types: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    holders: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    #: The top organic results as pulled: `[{rank, url, domain, title, snippet}]`. None for a pull made before these were kept.
    results: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    #: The reading of intent made from this pull (`app.decisions.serp_intent`), so one pull is read once.
    reading: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    #: The "People also ask" questions on the page as pulled. None for a pull made before these were kept; an empty list when the page had none.
    questions: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    #: The Google AI Overview summary & cited references from the SERP pull (`{"markdown": str, "references": [...]}`).
    ai_overview: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    #: The Google AI Mode response & cited references (`{"markdown": str, "references": [...]}`).
    ai_mode: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="dataforseo")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SerSiteEngine(Base):
    """A search engine the client's SE Ranking project tracks, with its name ("Google USA").

    Rankings, keywords and competitors are stored per `site_engine_id`, which says nothing on its own. Readings that
    group by keyword use one engine per client (services/rank_engine.py), and this is how it is chosen and labelled.
    """

    __tablename__ = "ser_site_engines"
    __table_args__ = (UniqueConstraint("client_id", "site_engine_id", name="uq_ser_site_engines_grain"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clients.id"), nullable=False)
    site_engine_id: Mapped[str] = mapped_column(String(64), nullable=False)
    search_engine_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    region_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    keyword_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
