"""Keep staging tables out of the write-ahead log, and clear what finished jobs left in them.

Staging holds one job's rows between the fetch and the save, and is worthless after. Written as ordinary tables, every one
of those rows was also copied to the point-in-time recovery archive, which is billed as network traffic. An unlogged table
is not. If the database crashes these tables come back empty and the pull that was running is pulled again.

Changing a table to unlogged rewrites it, which also gives back the space its deleted rows held.

Revision ID: 0133_unlogged_staging
Revises: 0132_task_routing
"""

from alembic import op

revision = "0133_unlogged_staging"
down_revision = "0132_task_routing"
branch_labels = None
depends_on = None

TABLES = (
    "staging_ga4_events", "staging_ga4_traffic", "staging_gsc_daily", "staging_gsc_pages", "staging_gsc_query_pages",
    "staging_ser_ai_checks", "staging_ser_ai_presence", "staging_ser_ai_prompts", "staging_ser_ai_tracker_stats",
    "staging_ser_audit_issues", "staging_ser_audit_pages", "staging_ser_competitors", "staging_ser_keywords",
    "staging_ser_positions", "staging_ser_site_summary",
)


def upgrade() -> None:
    # One table at a time, each on its own: holding several of these locks together could deadlock with a running pull.
    with op.get_context().autocommit_block():
        for table in TABLES:
            # Only jobs that ended a day ago: one marked failed more recently may still be saving from its rows.
            op.execute(
                f"DELETE FROM {table} s USING sync_jobs j WHERE j.id = s.job_id "
                "AND j.status IN ('successful', 'partial', 'failed') AND j.completed_at < now() - interval '1 day'"
            )
            op.execute(f"ALTER TABLE {table} SET UNLOGGED")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} SET LOGGED")
