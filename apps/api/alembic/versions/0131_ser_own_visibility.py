"""The client's own search visibility from SE Ranking's competitor payload, per engine and date, for a like-for-like comparison.

Revision ID: 0131_ser_own_visibility
Revises: 0130_ga4_lead_sessions
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0131_ser_own_visibility"
down_revision = "0130_ga4_lead_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "facts_ser_own_visibility",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("site_engine_id", sa.String(64), nullable=False),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("domain", sa.Text(), nullable=True),
        sa.Column("visibility", sa.Numeric(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("client_id", "site_engine_id", "metric_date", name="uq_facts_ser_own_visibility_grain"),
    )
    op.create_index("ix_facts_ser_own_visibility_client", "facts_ser_own_visibility", ["client_id"])


def downgrade() -> None:
    op.drop_index("ix_facts_ser_own_visibility_client", table_name="facts_ser_own_visibility")
    op.drop_table("facts_ser_own_visibility")
