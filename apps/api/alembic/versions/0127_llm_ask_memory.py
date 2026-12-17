"""Let a client's AI visibility runs skip the memory reading.

Revision ID: 0127_llm_ask_memory
Revises: 0126_llm_response_reading
"""

from alembic import op
import sqlalchemy as sa

revision = "0127_llm_ask_memory"
down_revision = "0126_llm_response_reading"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("client_llm_settings", sa.Column("ask_memory", sa.Boolean(), nullable=False, server_default="true"))


def downgrade() -> None:
    op.drop_column("client_llm_settings", "ask_memory")
