"""Simulator catalog, project grants and one pinned attempt per request."""

from alembic import op

revision = "0003_gateway"
down_revision = "0002_identity"
branch_labels = None
depends_on = None

BASE = """id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT now(),
    org_id uuid NOT NULL REFERENCES organizations, UNIQUE(org_id,id)"""
CONFIG = (
    BASE + """, version bigint NOT NULL DEFAULT 1, updated_at timestamptz NOT NULL DEFAULT now()"""
)
PROJECT = """project_id uuid NOT NULL,
    FOREIGN KEY(org_id,project_id) REFERENCES projects(org_id,id),
    UNIQUE(org_id,project_id,id)"""
TABLES = {
    "provider_configurations": f"""{CONFIG}, label text NOT NULL, slug text NOT NULL,
        kind text NOT NULL CHECK(kind='simulator'), enabled boolean NOT NULL,
        envelope bytea, key_version int NOT NULL DEFAULT 1 CHECK(key_version=1),
        UNIQUE(org_id,slug), UNIQUE(org_id,label)""",
    "models": f"""{CONFIG}, provider_id uuid NOT NULL, upstream_name text NOT NULL,
        public_id text NOT NULL, enabled boolean NOT NULL DEFAULT false,
        context_limit int NOT NULL DEFAULT 8192, output_limit int NOT NULL DEFAULT 2048,
        json_attempt_timeout_ms int CHECK(json_attempt_timeout_ms BETWEEN 1 AND 600000),
        first_token_timeout_ms int CHECK(first_token_timeout_ms BETWEEN 1 AND 600000),
        FOREIGN KEY(org_id,provider_id) REFERENCES provider_configurations(org_id,id),
        UNIQUE(org_id,public_id), UNIQUE(org_id,provider_id,upstream_name)""",
    "project_models": f"""{CONFIG}, {PROJECT}, model_id uuid NOT NULL,
        enabled boolean NOT NULL DEFAULT true, UNIQUE(org_id,project_id,model_id),
        FOREIGN KEY(org_id,model_id) REFERENCES models(org_id,id)""",
    "gateway_api_keys": f"""{CONFIG}, {PROJECT}, label text NOT NULL,
        creator_id uuid NOT NULL REFERENCES users, display_prefix text NOT NULL,
        digest bytea NOT NULL UNIQUE CHECK(octet_length(digest)=32),
        scopes text[] NOT NULL CHECK(cardinality(scopes)>0 AND
            scopes <@ ARRAY['models:read','chat:write']::text[]),
        restricted boolean NOT NULL, expires_at timestamptz, revoked_at timestamptz,
        last_used_at timestamptz""",
    "key_models": """org_id uuid NOT NULL, project_id uuid NOT NULL,
        key_id uuid NOT NULL, model_id uuid NOT NULL,
        PRIMARY KEY(org_id,project_id,key_id,model_id),
        FOREIGN KEY(org_id,project_id,key_id) REFERENCES gateway_api_keys(org_id,project_id,id),
        FOREIGN KEY(org_id,project_id,model_id) REFERENCES
            project_models(org_id,project_id,model_id)""",
    "provider_attempts": f"""{BASE}, {PROJECT}, key_id uuid NOT NULL, model_id uuid NOT NULL,
        simulated boolean NOT NULL DEFAULT true CHECK(simulated),
        output_cap int NOT NULL CHECK(output_cap>0), timeout_ms int NOT NULL CHECK(timeout_ms>0),
        outcome text NOT NULL CHECK(outcome IN ('started','success','timeout','failed')),
        duration_ms int CHECK(duration_ms>=0), input_tokens int, output_tokens int,
        FOREIGN KEY(org_id,project_id,key_id) REFERENCES gateway_api_keys(org_id,project_id,id),
        FOREIGN KEY(org_id,project_id,model_id) REFERENCES
            project_models(org_id,project_id,model_id)""",
}


def upgrade() -> None:
    for table, columns in TABLES.items():
        op.execute(f"CREATE TABLE {table} ({columns})")
    op.execute("CREATE INDEX key_use ON provider_attempts(org_id,project_id,key_id,created_at)")
    op.execute("CREATE INDEX model_grants ON project_models(org_id,model_id)")
    op.execute(f"GRANT SELECT, INSERT ON {', '.join(TABLES)} TO nexus_app")
    op.execute("""GRANT UPDATE ON provider_configurations, models, project_models,
        gateway_api_keys TO nexus_app""")
    op.execute("GRANT DELETE ON key_models TO nexus_app")
    op.execute("""GRANT UPDATE(outcome,duration_ms,input_tokens,output_tokens)
        ON provider_attempts TO nexus_app""")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
