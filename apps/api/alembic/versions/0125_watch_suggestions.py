"""Add watch_suggestions: unwatched searches worth watching, with the reason and what was decided.

Revision ID: 0125_watch_suggestions
Revises: 0124_task_teamwork_removed
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0125_watch_suggestions"
down_revision = "0124_task_teamwork_removed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "watch_suggestions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("term", sa.String(400), nullable=False),
        sa.Column("term_key", sa.String(400), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("written_by", sa.String(16), nullable=False, server_default="numbers"),
        sa.Column("bucket_name", sa.String(160), nullable=True),
        sa.Column("swap_keyword", sa.String(400), nullable=True),
        sa.Column("numbers", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("generated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("client_id", "term_key", name="uq_watch_suggestion_term"),
    )


def downgrade() -> None:
    op.drop_table("watch_suggestions")
