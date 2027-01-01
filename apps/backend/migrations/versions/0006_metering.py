"""Simulator rates, UTC holds, append-only usage and durable refund targets."""

from alembic import op

revision = "0006_metering"
down_revision = "0005_decisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE model_prices (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL, model_id uuid NOT NULL,
        effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        input_rate numeric(18,6) NOT NULL CHECK(input_rate>=0),
        output_rate numeric(18,6) NOT NULL CHECK(output_rate>=0),
        UNIQUE(org_id,model_id,id), UNIQUE(org_id,model_id,effective_at),
        FOREIGN KEY(org_id,model_id) REFERENCES models(org_id,id))""")
    op.execute("""INSERT INTO model_prices(org_id,model_id,input_rate,output_rate)
        SELECT org_id,id,CASE WHEN upstream_name='compact' THEN 0.5 ELSE 1 END,
            CASE WHEN upstream_name='compact' THEN 1 ELSE 2 END FROM models""")
    op.execute("""CREATE TABLE rate_limit_policies (
        org_id uuid NOT NULL REFERENCES organizations, scope text NOT NULL
            CHECK(scope IN ('organization','project','key','provider','model')),
        target uuid NOT NULL, dimension text NOT NULL CHECK(dimension IN ('rpm','tpm')),
        capacity int NOT NULL CHECK(capacity BETWEEN 1 AND 10000000),
        per_minute int NOT NULL CHECK(per_minute BETWEEN 1 AND 10000000),
        generation uuid NOT NULL DEFAULT gen_random_uuid(),
        PRIMARY KEY(org_id,scope,target,dimension))""")
    op.execute("""CREATE TABLE budgets (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations,
        project_id uuid, monthly_usd numeric(30,12) CHECK(monthly_usd>=0),
        mode text NOT NULL DEFAULT 'hard' CHECK(mode IN ('hard','soft')),
        warning_fraction numeric(6,5) NOT NULL DEFAULT 0.8
            CHECK(warning_fraction>0 AND warning_fraction<=1),
        UNIQUE NULLS NOT DISTINCT(org_id,project_id),
        FOREIGN KEY(org_id,project_id) REFERENCES projects(org_id,id))""")
    op.execute("INSERT INTO budgets(org_id) SELECT id FROM organizations")
    op.execute("INSERT INTO budgets(org_id,project_id) SELECT org_id,id FROM projects")
    op.execute("""CREATE TABLE budget_periods (
        budget_id uuid NOT NULL REFERENCES budgets,
        month date NOT NULL CHECK(extract(day FROM month)=1),
        spent numeric(30,12) NOT NULL DEFAULT 0 CHECK(spent>=0),
        held numeric(30,12) NOT NULL DEFAULT 0 CHECK(held>=0),
        warned boolean NOT NULL DEFAULT false, PRIMARY KEY(budget_id,month))""")
    op.execute("""ALTER TABLE gateway_requests ADD CONSTRAINT request_metering_identity
        UNIQUE(org_id,id)""")
    op.execute("""CREATE TABLE metered_attempts (
        attempt_id uuid PRIMARY KEY, request_id uuid NOT NULL,
        org_id uuid NOT NULL,model_id uuid NOT NULL,
        FOREIGN KEY(org_id,request_id) REFERENCES gateway_requests(org_id,id),
        price_id uuid NOT NULL, period date NOT NULL,
        estimated_input int NOT NULL CHECK(estimated_input>=0),
        lease_until timestamptz NOT NULL, dispatched boolean NOT NULL DEFAULT false,
        dispatch_id uuid GENERATED ALWAYS AS (CASE WHEN dispatched THEN attempt_id END) STORED,
        settled_at timestamptz, review boolean NOT NULL DEFAULT false,
        FOREIGN KEY(org_id,model_id,price_id) REFERENCES model_prices(org_id,model_id,id))""")
    op.execute(
        """ALTER TABLE provider_attempts
        ADD CONSTRAINT attempt_metering_identity UNIQUE(org_id,model_id,request_id,id)"""
    )
    op.execute("""ALTER TABLE metered_attempts
        ADD FOREIGN KEY(org_id,model_id,request_id,dispatch_id)
        REFERENCES provider_attempts(org_id,model_id,request_id,id)""")
    op.execute("""CREATE INDEX expired_holds ON metered_attempts(lease_until)
        WHERE settled_at IS NULL""")
    op.execute("""CREATE TABLE budget_reservations (
        attempt_id uuid NOT NULL REFERENCES metered_attempts, budget_id uuid NOT NULL,
        month date NOT NULL, amount numeric(30,12) NOT NULL CHECK(amount>=0),
        closed_at timestamptz, PRIMARY KEY(attempt_id,budget_id),
        FOREIGN KEY(budget_id,month) REFERENCES budget_periods)""")
    op.execute("""CREATE TABLE usage_events (
        attempt_id uuid NOT NULL REFERENCES metered_attempts,
        revision int NOT NULL CHECK(revision>0),
        event_key text NOT NULL, source text NOT NULL CHECK(source IN
            ('unsent','estimated','reported','manual')), actor text NOT NULL,
        reason text NOT NULL, evidence text, created_at timestamptz NOT NULL DEFAULT now(),
        input_delta bigint NOT NULL, output_delta bigint NOT NULL,
        usd_delta numeric(30,12) NOT NULL,
        PRIMARY KEY(attempt_id,revision), UNIQUE(attempt_id,event_key))""")
    op.execute("""CREATE TABLE token_settlements (
        attempt_id uuid PRIMARY KEY REFERENCES metered_attempts, buckets jsonb NOT NULL,
        reserved int NOT NULL, desired bigint NOT NULL CHECK(desired>=0),
        revision int NOT NULL DEFAULT 0, applied int NOT NULL DEFAULT 0,
        needs_review boolean NOT NULL DEFAULT false, updated_at timestamptz NOT NULL DEFAULT now(),
        CHECK(applied<=revision))""")
    op.execute("""CREATE INDEX pending_tokens ON token_settlements(updated_at)
        WHERE applied<revision AND NOT needs_review""")
    op.execute("""CREATE TABLE adjustment_grants (
        org_id uuid NOT NULL REFERENCES organizations, operator_name name NOT NULL,
        PRIMARY KEY(org_id,operator_name))""")
    op.execute("""CREATE FUNCTION enforce_manual_actor() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.source='manual' AND (
                session_user IN ('nexus_app','nexus_migrate') OR NEW.actor<>session_user OR
                NOT EXISTS (SELECT FROM adjustment_grants g JOIN metered_attempts m
                    ON g.org_id=m.org_id WHERE m.attempt_id=NEW.attempt_id
                    AND g.operator_name=session_user))
            THEN RAISE EXCEPTION 'No manual posting permission'; END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER adjustment_actor BEFORE INSERT ON usage_events
        FOR EACH ROW EXECUTE FUNCTION enforce_manual_actor()""")
    op.execute("""GRANT SELECT,INSERT ON model_prices,usage_events TO nexus_app""")
    op.execute("""GRANT SELECT,INSERT,UPDATE ON rate_limit_policies,budgets,budget_periods,
        metered_attempts,budget_reservations,token_settlements TO nexus_app""")
    op.execute("GRANT UPDATE(id) ON gateway_requests TO nexus_app")
    op.execute("GRANT SELECT ON adjustment_grants TO nexus_app")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT FROM metered_attempts) OR EXISTS(SELECT FROM rate_limit_policies)
            OR EXISTS(SELECT FROM budgets WHERE monthly_usd IS NOT NULL)
        THEN RAISE EXCEPTION 'Preserve metering data with a backup restore'; END IF;
        END $$""")
    op.execute("DROP TRIGGER adjustment_actor ON usage_events")
    op.execute("DROP FUNCTION enforce_manual_actor()")
    for table in (
        "adjustment_grants",
        "token_settlements",
        "usage_events",
        "budget_reservations",
        "metered_attempts",
        "budget_periods",
        "budgets",
        "rate_limit_policies",
        "model_prices",
    ):
        op.execute(f"DROP TABLE {table}")
    op.execute("ALTER TABLE provider_attempts DROP CONSTRAINT attempt_metering_identity")
    op.execute("ALTER TABLE gateway_requests DROP CONSTRAINT request_metering_identity")
    op.execute("REVOKE UPDATE(id) ON gateway_requests FROM nexus_app")
