import enum
import uuid
from decimal import Decimal
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class ClientStatus(str, enum.Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    ONBOARDING = "onboarding"
    ARCHIVED = "archived"


#: Clients whose data is pulled, planned and paid for. A paused or archived
#: client kept syncing GSC, GA4 and SE Ranking and kept being priced for SERP
#: pulls, because only some of the loops asked.
WORKED_STATUSES = (ClientStatus.ACTIVE, ClientStatus.ONBOARDING)


class Tier(Base):
    __tablename__ = "tiers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tier_name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    tracked_keyword_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tracked_prompt_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_allowance: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    update_allowance: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    growth_action_allowance: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conversion_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reporting_level: Mapped[str] = mapped_column(String(50), nullable=False, default="standard")
    # monthly | bi_weekly | weekly — Watch List keyword/prompt check frequency
    watchlist_cadence: Mapped[str] = mapped_column(String(32), nullable=False, default="monthly")
    # monthly | quarterly — how often the allowances above are spent. Legacy
    # clients buy one of each per quarter, which no integer can say: at 1 the
    # engine plans one every month, and at 0 it plans nothing ever.
    plan_cadence: Mapped[str] = mapped_column(String(16), nullable=False, default="monthly")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    clients: Mapped[list["Client"]] = relationship(back_populates="tier")


class ClientGroup(Base):
    """A set of clients that belong together, such as the sites of one company. Each site is still its own client."""

    __tablename__ = "client_groups"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    tier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tiers.id"), nullable=False)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    primary_market: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Pull Search Console searches lean: daily for the last 190 days and monthly before, no country or device. Nothing
    #: in the tool reads country or device, and most rows are a single impression. Changing it rebuilds the client's rows.
    gsc_lean_pull: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    #: lead_gen | ecommerce | both. Null is "not said yet". An ecommerce client is measured on
    #: orders and revenue, a lead-gen client on leads; the dashboard and baseline read this.
    business_model: Mapped[str | None] = mapped_column(String(16), nullable=True)
    service_reporting: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    #: execution: we do the work and track it here. consulting: we review the data and give the client's own team a portal of published findings and action plans, advisory only (we do not do the work).
    service_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="execution", server_default="execution")
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("client_groups.id", ondelete="SET NULL"), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/New_York")
    #: The Teamwork tasklist a sent growth action lands in. The site and token
    #: are install-wide; this is the only per-client part of the mapping.
    teamwork_tasklist_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The Teamwork project content goes to. Each calendar item gets its own list in it.
    teamwork_content_project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The margin a keyword→page match must clear to be proposed, calibrated
    #: against this client's own Search Console pairs. One global number
    #: would be too loose for a site of near-identical pages and too tight
    #: for a varied one.
    keyword_match_margin: Mapped[float | None] = mapped_column(Numeric, nullable=True)
    #: Fallback goal, used only when there is no projection to read a
    #: checkpoint from. The dashboard's goal comes from the curve.
    monthly_lead_goal: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: What one lead is worth to this client, in their currency.
    #:
    #: Without it every client's lead is worth the same, and the engine
    #: ranks a leaking blog post on an AC company's site — where one job is
    #: five figures — the same as one on a site selling a $40 subscription.
    #: Null means unknown, and the engine falls back to counting leads.
    lead_value: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    #: Hand corrections to the projected goals, keyed by checkpoint month
    #: ("3", "6", "12"). Held apart from the frozen projection so re-running it
    #: does not quietly discard a correction someone made on purpose.
    lead_goal_overrides: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    account_sheet_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The client's Google Ads account (digits only), and how the last pull of it went.
    google_ads_customer_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    google_ads_last_pull_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    google_ads_last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Other names people search this brand by — "acc technical services" for
    #: ACCTek. The name and the domain are not enough: a query that names the
    #: business is navigation whatever it is spelled as, and no rewrite or
    #: link moves it. Stored lowercase; matched as a phrase.
    brand_aliases: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    #: Up to three competitor domains the team names. The gap analysis reads
    #: their top-ranking terms; nothing is read for a client that names none.
    competitor_domains: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    # Enterprise (and optional overrides): agreement-specific plan amounts
    custom_tracked_keyword_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    custom_tracked_prompt_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    custom_content_allowance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    custom_update_allowance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    custom_growth_action_allowance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    custom_watchlist_cadence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Ceiling on prompts per AI-search run for this client. Billed at 200
    # credits each, so the cap is per-client: most accounts stay small, a few
    # high-value ones justify more.
    ai_search_prompt_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Pages one site crawl may fetch. Null uses the default (500).
    crawl_page_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Declared sitemap, for sites where discovery cannot find one.
    sitemap_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    #: Path this client's site occupies on `domain`, for a brand that lives in a
    #: folder of a larger site. Null is the whole domain. The path never belongs
    #: in `domain` itself: that field is a host everywhere it is read, and a path
    #: there is silently joined onto GA4 and GSC paths that already contain it.
    path_prefix: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Dashboard baseline snapshot (calculator / contract start)
    baseline_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The window the snapshot was measured over. Previously only the end date
    # (baseline_as_of) was kept and the start survived as free text in notes.
    baseline_period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    baseline_period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    baseline_monthly_sessions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    baseline_monthly_leads: Mapped[int | None] = mapped_column(Integer, nullable=True)
    baseline_lead_rate_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    baseline_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    baseline_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Client voice, tone, and editorial style guidelines injected into AI drafts and recommendations.
    style_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Words and phrases the Decision engine never puts forward for this client as a term, a title target or an FAQ question
    #: ("natural" for a brand that is not 100% natural, "florida" for one widening beyond it).
    excluded_terms: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    #: What a strategist has to know about this site before changing it: where an FAQ can go, the brand lines not to touch,
    #: who makes updates and how hard they are. Shown in the data at the foot of a growth action.
    site_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Frozen growth projection (3/6/9/12-month checkpoints) plus the inputs and
    # the date it was generated, so a stale set reads as stale.
    baseline_projection_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[ClientStatus] = mapped_column(
        Enum(ClientStatus, name="client_status", values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=ClientStatus.ONBOARDING,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    tier: Mapped[Tier] = relationship(back_populates="clients")
    group: Mapped["ClientGroup | None"] = relationship()
