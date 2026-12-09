"""Add moved_from to engine_tasks: the month an unfinished action was first planned for, once it is moved to a later one.

Revision ID: 0122_engine_task_moved_from
Revises: 0121_llm_check_cadence
"""

from alembic import op
import sqlalchemy as sa

revision = "0122_engine_task_moved_from"
down_revision = "0121_llm_check_cadence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("engine_tasks", sa.Column("moved_from", sa.String(7), nullable=True))


def downgrade() -> None:
    op.drop_column("engine_tasks", "moved_from")
