"""The search engines each client's SE Ranking project tracks, with their names, so rank readings use one engine.

Revision ID: 0129_ser_site_engines
Revises: 0128_client_excluded_terms
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0129_ser_site_engines"
down_revision = "0128_client_excluded_terms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ser_site_engines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("site_engine_id", sa.String(64), nullable=False),
        sa.Column("search_engine_id", sa.String(64), nullable=True),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("region_name", sa.String(255), nullable=True),
        sa.Column("keyword_count", sa.Integer(), nullable=True),
        sa.Column("raw", postgresql.JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("client_id", "site_engine_id", name="uq_ser_site_engines_grain"),
    )


def downgrade() -> None:
    op.drop_table("ser_site_engines")
