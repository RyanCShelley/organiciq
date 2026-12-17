"""Terms the Decision engine never puts forward for a client, and notes on what its site allows.

Revision ID: 0128_client_excluded_terms
Revises: 0127_llm_ask_memory
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0128_client_excluded_terms"
down_revision = "0127_llm_ask_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("clients", sa.Column("excluded_terms", postgresql.JSONB(), nullable=True))
    op.add_column("clients", sa.Column("site_notes", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("clients", "site_notes")
    op.drop_column("clients", "excluded_terms")
