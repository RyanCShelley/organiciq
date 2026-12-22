"""Visits with at least one lead, stored beside visits, so every lead rate is one division.

NULL means not measured (rows pulled before this column, or a client with no lead events);
0 means measured and none.

Revision ID: 0130_ga4_lead_sessions
Revises: 0129_ser_site_engines
"""

from alembic import op
import sqlalchemy as sa

revision = "0130_ga4_lead_sessions"
down_revision = "0129_ser_site_engines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("facts_ga4_traffic", sa.Column("lead_sessions", sa.Numeric(), nullable=True))


def downgrade() -> None:
    op.drop_column("facts_ga4_traffic", "lead_sessions")
