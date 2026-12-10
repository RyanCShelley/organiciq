"""Add page_checks: one page read on demand, kept apart from the site crawl.

Revision ID: 0123_page_checks
Revises: 0122_engine_task_moved_from
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0123_page_checks"
down_revision = "0122_engine_task_moved_from"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "page_checks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("raw_url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("checked_on", sa.Date(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_by", sa.String(320), nullable=False),
        sa.Column("was_read", sa.Boolean(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("indexable", sa.Boolean(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.Column("word_count", sa.Integer(), nullable=True),
        sa.Column("in_sitemap", sa.Boolean(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("client_id", "normalized_url", name="uq_page_checks_client_url"),
    )
    op.create_index("ix_page_checks_client_checked", "page_checks", ["client_id", "checked_at"])


def downgrade() -> None:
    op.drop_index("ix_page_checks_client_checked", table_name="page_checks")
    op.drop_table("page_checks")
