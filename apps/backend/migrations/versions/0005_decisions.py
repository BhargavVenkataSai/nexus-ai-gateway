"""Retain routing decisions without inventing historical provider responses."""

from alembic import op

revision = "0005_decisions"
down_revision = "0005_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE provider_attempts
        ADD COLUMN selection_reason text NOT NULL DEFAULT 'legacy',
        ADD COLUMN failure_category text CHECK(failure_category IN
            ('timeout','cancelled','protocol','transport','throttled','credentials',
             'upstream','internal','unknown')),
        ADD COLUMN upstream_status smallint CHECK(upstream_status BETWEEN 100 AND 599)""")
    op.execute("""UPDATE provider_attempts SET failure_category=CASE outcome
        WHEN 'failed' THEN 'unknown' WHEN 'timeout' THEN 'timeout'
        WHEN 'cancelled' THEN 'cancelled' END""")
    op.execute("""ALTER TABLE gateway_requests
        ADD COLUMN final_status text NOT NULL DEFAULT 'pending'
            CHECK(final_status IN (
               'pending','success','failed','timeout','cancelled','rejected','unknown')),
        ADD COLUMN final_reason text NOT NULL DEFAULT 'pending',
        ADD COLUMN skipped_candidates jsonb NOT NULL DEFAULT '[]'
            CHECK(jsonb_typeof(skipped_candidates)='array')""")
    op.execute("""UPDATE gateway_requests r SET final_status=CASE WHEN last.outcome='started'
        THEN 'unknown' ELSE last.outcome END,final_reason='legacy'
        FROM (SELECT DISTINCT ON (request_id) request_id,outcome FROM provider_attempts
        ORDER BY request_id,ordinal DESC) last WHERE r.id=last.request_id""")
    op.execute(
        """GRANT UPDATE(failure_category,upstream_status) ON provider_attempts TO nexus_app"""
    )
    op.execute("""GRANT UPDATE(final_status,final_reason,skipped_candidates)
        ON gateway_requests TO nexus_app""")


def downgrade() -> None:
    op.execute("""ALTER TABLE gateway_requests DROP COLUMN final_status,
        DROP COLUMN final_reason,DROP COLUMN skipped_candidates""")
    op.execute("""ALTER TABLE provider_attempts DROP COLUMN selection_reason,
        DROP COLUMN failure_category,DROP COLUMN upstream_status""")
