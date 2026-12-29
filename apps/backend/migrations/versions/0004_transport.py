"""Record stream attempts and terminal disconnects without payloads."""

from alembic import op

revision = "0004_transport"
down_revision = "0003_gateway"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE provider_attempts
        ADD COLUMN streaming boolean NOT NULL DEFAULT false,
        DROP CONSTRAINT provider_attempts_outcome_check,
        ADD CONSTRAINT transport_outcome CHECK(
          outcome IN ('started','success','timeout','failed','cancelled'))""")


def downgrade() -> None:
    op.execute("UPDATE provider_attempts SET outcome='failed' WHERE outcome='cancelled'")
    op.execute("""ALTER TABLE provider_attempts
        DROP COLUMN streaming,
        DROP CONSTRAINT transport_outcome,
        ADD CONSTRAINT provider_attempts_outcome_check CHECK(
          outcome IN ('started','success','timeout','failed'))""")
