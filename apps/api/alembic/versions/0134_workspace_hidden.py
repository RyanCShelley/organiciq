"""Support both pilot revisions of 0133 without losing existing activations."""
from alembic import op

revision = "0134_workspace_hidden"
down_revision = "0133_owner_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE workspace_clients ADD COLUMN IF NOT EXISTS hidden BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade():
    # Keep the column and its values. Removing it would re-enable hidden clients
    # on upgrade. Close owner access before rolling back to an older app.
    pass
