"""Add teamwork_removed_at to engine_tasks: when a sent task was found deleted in Teamwork, so it can be sent again.

Revision ID: 0124_task_teamwork_removed
Revises: 0123_page_checks
"""

from alembic import op
import sqlalchemy as sa

revision = "0124_task_teamwork_removed"
down_revision = "0123_page_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("engine_tasks", sa.Column("teamwork_removed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("engine_tasks", "teamwork_removed_at")
