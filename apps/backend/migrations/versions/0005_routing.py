"""Preserve pinned attempts as the first dispatch of each logical request."""

from alembic import op

revision = "0005_routing"
down_revision = "0004_transport"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE routing_policies (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), org_id uuid NOT NULL,
        project_id uuid NOT NULL, alias text NOT NULL, revision int NOT NULL CHECK(revision>0),
        created_at timestamptz NOT NULL DEFAULT now(), policy jsonb NOT NULL,
        FOREIGN KEY(org_id,project_id) REFERENCES projects(org_id,id),
        UNIQUE(org_id,project_id,alias,revision), UNIQUE(org_id,project_id,id))""")
    op.execute("""CREATE TABLE gateway_requests (
        id uuid PRIMARY KEY, org_id uuid NOT NULL, project_id uuid NOT NULL,
        key_id uuid NOT NULL, policy_id uuid, streaming boolean NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(org_id,project_id,key_id,id,streaming),
        FOREIGN KEY(org_id,project_id,key_id) REFERENCES gateway_api_keys(org_id,project_id,id),
        FOREIGN KEY(org_id,project_id,policy_id)
            REFERENCES routing_policies(org_id,project_id,id))""")
    op.execute("""INSERT INTO gateway_requests(id,org_id,project_id,key_id,streaming,created_at)
        SELECT id,org_id,project_id,key_id,streaming,created_at FROM provider_attempts""")
    op.execute("""ALTER TABLE provider_attempts ADD COLUMN request_id uuid,
        ADD COLUMN ordinal int NOT NULL DEFAULT 1 CHECK(ordinal BETWEEN 1 AND 3)""")
    op.execute("UPDATE provider_attempts SET request_id=id")
    op.execute("""ALTER TABLE provider_attempts ALTER COLUMN request_id SET NOT NULL,
        ADD UNIQUE(request_id,ordinal),
        ADD FOREIGN KEY(org_id,project_id,key_id,request_id,streaming)
        REFERENCES gateway_requests(org_id,project_id,key_id,id,streaming)""")
    op.execute("GRANT SELECT, INSERT ON gateway_requests, routing_policies TO nexus_app")


def downgrade() -> None:
    # Older schemas cannot represent the grouping. Refuse a lossy rollback.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM routing_policies) OR EXISTS (
            SELECT FROM gateway_requests r LEFT JOIN provider_attempts a
            ON a.request_id=r.id WHERE a.id IS DISTINCT FROM r.id OR a.ordinal<>1)
        THEN RAISE EXCEPTION 'Phase 5 data requires a backup restore to downgrade';
        END IF;
        END $$""")
    op.execute("ALTER TABLE provider_attempts DROP COLUMN request_id, DROP COLUMN ordinal")
    op.execute("DROP TABLE gateway_requests")
    op.execute("DROP TABLE routing_policies")
