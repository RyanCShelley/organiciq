"""Store who owns a plan item and its priority, leaving existing items unclassified."""

from alembic import op
import sqlalchemy as sa

revision = "0132_task_routing"
down_revision = "0131_ser_own_visibility"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("engine_tasks", sa.Column("owner_role", sa.String(32), nullable=True))
    op.add_column("engine_tasks", sa.Column("priority", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("engine_tasks", "priority")
    op.drop_column("engine_tasks", "owner_role")
