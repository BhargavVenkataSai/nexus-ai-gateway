"""Establish the migration marker without creating business tables."""

from alembic import op

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON alembic_version TO nexus_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON alembic_version FROM nexus_app")
