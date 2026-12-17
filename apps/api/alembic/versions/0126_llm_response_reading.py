"""Mark each AI answer as a search or a memory reading, and record the model that gave it.

Until now only Perplexity searched the web; ChatGPT, Gemini and Claude answered from training alone. Those old answers
are marked "memory" so they are not mistaken for the search answers that follow.

Revision ID: 0126_llm_response_reading
Revises: 0125_watch_suggestions
"""

from alembic import op
import sqlalchemy as sa

revision = "0126_llm_response_reading"
down_revision = "0125_watch_suggestions"
branch_labels = None
depends_on = None

OLD_MODELS = {"ChatGPT": "gpt-4o-mini", "Gemini": "gemini-2.5-flash", "Claude": "claude-haiku-4-5-20251001", "Perplexity": "sonar"}


def upgrade() -> None:
    op.add_column("llm_responses", sa.Column("reading", sa.String(16), nullable=False, server_default="search"))
    op.add_column("llm_responses", sa.Column("model", sa.String(64), nullable=True))
    op.execute("UPDATE llm_responses SET reading = 'memory' WHERE platform <> 'Perplexity'")
    for platform, model in OLD_MODELS.items():
        op.execute(sa.text("UPDATE llm_responses SET model = :model WHERE platform = :platform").bindparams(model=model, platform=platform))


def downgrade() -> None:
    op.drop_column("llm_responses", "model")
    op.drop_column("llm_responses", "reading")
