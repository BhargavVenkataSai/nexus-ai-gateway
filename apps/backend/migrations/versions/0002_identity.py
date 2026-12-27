"""Verified accounts, session lineage and tenant boundaries."""

from alembic import op

revision = "0002_identity"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None

ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_at timestamptz NOT NULL DEFAULT now()"
ROLE = "role text NOT NULL CHECK (role IN ('owner','administrator','developer','viewer'))"
VERSION = "version bigint NOT NULL DEFAULT 1, updated_at timestamptz NOT NULL DEFAULT now()"
TABLES = {
    "users": f"""{ID}, email_canonical text UNIQUE NOT NULL, name text NOT NULL,
        password_hash text NOT NULL, verified_at timestamptz, disabled_at timestamptz,
        session_version int NOT NULL DEFAULT 1""",
    "action_tokens": f"""{ID}, user_id uuid NOT NULL REFERENCES users,
        purpose text NOT NULL CHECK(purpose IN ('verify','reset')),
        email_canonical text NOT NULL, digest text UNIQUE NOT NULL,
        pending_hash text, pending_name text,
        expires_at timestamptz NOT NULL, used_at timestamptz""",
    "user_sessions": f"""{ID}, user_id uuid NOT NULL REFERENCES users, session_version int NOT NULL,
        expires_at timestamptz NOT NULL, last_refreshed_at timestamptz, revoked_at timestamptz""",
    "session_events": f"""{ID}, family_id uuid NOT NULL REFERENCES user_sessions,
        event text NOT NULL, request_id uuid NOT NULL""",
    "refresh_tokens": f"""{ID}, family_id uuid NOT NULL REFERENCES user_sessions,
        digest text UNIQUE NOT NULL, expires_at timestamptz NOT NULL,
        consumed_at timestamptz, revoked_at timestamptz, predecessor_id uuid UNIQUE,
        UNIQUE(family_id,id),
        FOREIGN KEY (family_id,predecessor_id) REFERENCES refresh_tokens(family_id,id)""",
    "refresh_rate_limits": """scope text NOT NULL, subject_digest text NOT NULL,
        window_start timestamptz NOT NULL, attempts int NOT NULL CHECK (attempts >= 0),
        PRIMARY KEY(scope,subject_digest,window_start)""",
    "organizations": f"""{ID}, {VERSION}, name text NOT NULL, slug text NOT NULL UNIQUE,
        status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled'))""",
    "organization_memberships": f"""org_id uuid NOT NULL REFERENCES organizations,
        user_id uuid NOT NULL REFERENCES users, {ROLE}, {VERSION},
        joined_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(org_id,user_id)""",
    "organization_invitations": f"""{ID}, org_id uuid NOT NULL REFERENCES organizations,
        email_canonical text NOT NULL, {ROLE}, inviter_id uuid NOT NULL REFERENCES users,
        digest text NOT NULL UNIQUE, expires_at timestamptz NOT NULL,
        state text NOT NULL DEFAULT 'pending'
            CHECK(state IN ('pending','accepted','revoked','expired')), UNIQUE(org_id,id)""",
    "projects": f"""{ID}, {VERSION}, org_id uuid NOT NULL REFERENCES organizations,
        name text NOT NULL, slug text NOT NULL,
        status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
        UNIQUE(org_id,slug), UNIQUE(org_id,id)""",
    "audit_events": f"""{ID}, org_id uuid NOT NULL REFERENCES organizations,
        actor_id uuid NOT NULL REFERENCES users, action text NOT NULL,
        target_id uuid NOT NULL, request_id uuid NOT NULL, role text,
        changed_fields text[] NOT NULL""",
}


def upgrade() -> None:
    for table, columns in TABLES.items():
        op.execute(f"CREATE TABLE {table} ({columns})")
    for index in (
        "action_user ON action_tokens(user_id,purpose)",
        "active_sessions ON user_sessions(user_id,created_at DESC,id DESC)"
        " WHERE revoked_at IS NULL",
        "family_events ON session_events(family_id,created_at)",
        "rate_cleanup ON refresh_rate_limits(window_start)",
        "user_orgs ON organization_memberships(user_id,org_id)",
        "inviter ON organization_invitations(inviter_id)",
        "audit_org ON audit_events(org_id,created_at DESC,id DESC)",
        "audit_actor ON audit_events(actor_id)",
    ):
        op.execute(f"CREATE INDEX {index}")
    op.execute("""CREATE UNIQUE INDEX live_refresh ON refresh_tokens(family_id)
        WHERE consumed_at IS NULL AND revoked_at IS NULL""")
    op.execute("""CREATE UNIQUE INDEX pending_invite
        ON organization_invitations(org_id,email_canonical) WHERE state='pending'""")
    op.execute(f"GRANT SELECT, INSERT ON {', '.join(TABLES)} TO nexus_app")
    op.execute("""GRANT UPDATE ON users, action_tokens, user_sessions, refresh_tokens,
        refresh_rate_limits, organizations, organization_memberships,
        organization_invitations, projects TO nexus_app""")
    op.execute("GRANT DELETE ON refresh_rate_limits, organization_memberships TO nexus_app")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
