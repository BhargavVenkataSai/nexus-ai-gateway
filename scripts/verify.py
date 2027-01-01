"""Rehearse the foundation in an isolated, disposable Compose project."""

import json
import os
import secrets
import socket
import ssl
import subprocess
import time
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from uuid import UUID, uuid4

from outages import exercise

ROOT = Path(__file__).resolve().parents[1]


def check_public_headers(headers: Message) -> None:
    if {
        "server",
        "via",
        "location",
        "x-powered-by",
        "x-runtime",
        "x-version",
    }.intersection(name.lower() for name in headers):
        raise RuntimeError("Unexpected identifying response header")


def main() -> None:
    # Never target the developer stack. Compose allocates a loopback port for this run.
    project = "nexus-check-" + uuid4().hex[:12]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        env = dict(os.environ, NEXUS_PORT=str(listener.getsockname()[1]))
    for key in (
        "POSTGRES_PASSWORD",
        "APP_DB_PASSWORD",
        "REDIS_PASSWORD",
        "JWT_SECRET",
        "IDENTITY_SECRET",
        "GATEWAY_KEY_SECRET",
        "PROVIDER_ENCRYPTION_KEY",
    ):
        env[key] = secrets.token_hex(32)

    def compose(*args: str, capture: bool = False) -> str:
        result = subprocess.run(
            ["docker", "compose", "-p", project, "-f", "docker-compose.yml", *args],
            cwd=ROOT,
            env=env,
            text=True,
            check=True,
            stdout=subprocess.PIPE if capture else None,
        )
        return (result.stdout or "").strip()

    def run(service: str, *command: str) -> None:
        compose("run", "--rm", "--no-deps", "-T", service, *command)

    try:
        compose("config", "--quiet")
        default = compose("config", "--services", capture=True).splitlines()
        assert "recovery-worker" in default
        compose(
            "build",
            "backend-checks",
            "recovery-worker",
            "frontend-checks",
            "backend",
            "frontend",
            "migrate",
        )
        try:
            compose("up", "-d", "--wait", "--wait-timeout", "180")
        except subprocess.CalledProcessError:
            compose("logs", "--tail", "15", "recovery-worker")
            raise
        active = compose("ps", "--all", "--services", capture=True).splitlines()
        assert "recovery-worker" in active
        print("Recovery worker: enabled, healthy, 60-second cycle", flush=True)
        pin = (ROOT / ".node-version").read_text().strip()
        node = compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "frontend-checks",
            "node",
            "--version",
            capture=True,
        )
        assert node == "v" + pin
        if os.environ.get("GITHUB_ACTIONS") == "true":
            assert os.environ["NEXUS_NODE_VERSION"] == pin
        print(
            f"Node: project={pin}, Docker checks={node}, CI pin checked if hosted",
            flush=True,
        )
        port = compose("port", "frontend", "8443", capture=True).rsplit(":", 1)[1]
        ca = compose(
            "exec",
            "-T",
            "frontend",
            "cat",
            "/data/caddy/pki/authorities/local/root.crt",
            capture=True,
        )
        context = ssl.create_default_context(cadata=ca)
        client = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
        origin = f"https://localhost:{int(port)}"

        def probe(path: str) -> int:
            try:
                response = client.open(origin + path, timeout=6)
            except HTTPError as exc:
                response = exc
            with response:
                check_public_headers(response.headers)
                UUID(response.headers["X-Request-ID"])
                assert response.headers["Cache-Control"] == "no-store"
                expected = "alive" if path.endswith("live") else "ready"
                if response.status == 503:
                    expected = "unavailable"
                assert json.load(response) == {"status": expected}
                return int(response.status)

        def expect(access: int, general: int) -> None:
            deadline = time.monotonic() + 45
            while True:
                observed = tuple(
                    probe(path)
                    for path in (
                        "/health/live",
                        "/health/ready/access",
                        "/health/ready",
                    )
                )
                if observed == (200, access, general):
                    print("Live / access / general", observed, flush=True)
                    return
                if time.monotonic() > deadline:
                    raise RuntimeError(f"Unexpected health responses {observed}")
                time.sleep(1)

        with client.open(origin + "/", timeout=6) as page:
            check_public_headers(page.headers)
            assert page.status == 200 and b'id="root"' in page.read()
            assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        expect(200, 200)
        try:
            client.open(origin + "/unknown-api/route", timeout=6)
        except HTTPError as exc:
            with exc:
                assert exc.code == 404
        else:
            raise RuntimeError("Unknown paths must not serve the account app")
        print("Health responses: status only, identifying headers absent", flush=True)
        run("backend-checks", "ruff", "format", "--check", ".")
        run("backend-checks", "ruff", "check", ".")
        run("backend-checks", "mypy")
        compose("stop", "recovery-worker")
        run("migrate", "alembic", "downgrade", "base")
        expect(503, 503)
        run("migrate", "alembic", "upgrade", "0004_transport")

        def sql(statement: str) -> str:
            return compose(
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "nexus_migrate",
                "-d",
                "nexus",
                "-v",
                "ON_ERROR_STOP=1",
                "-Atc",
                statement,
                capture=True,
            ).strip()

        # Exercise the backfill on both JSON and interrupted SSE before creating test tenants.
        sql("""DO $$ DECLARE
            u uuid; o uuid; p uuid; k uuid; cfg uuid; m uuid;
        BEGIN
            INSERT INTO users(email_canonical,name,password_hash)
                VALUES('migration@example.test','fixture','unused') RETURNING id INTO u;
            INSERT INTO organizations(name,slug) VALUES('fixture','fixture') RETURNING id INTO o;
            INSERT INTO projects(org_id,name,slug)
                VALUES(o,'fixture','fixture') RETURNING id INTO p;
            INSERT INTO gateway_api_keys(org_id,project_id,label,creator_id,display_prefix,
                digest,scopes,restricted)
                VALUES(o,p,'fixture',u,'fixture',decode(repeat('00',32),'hex'),
                ARRAY['chat:write'],false) RETURNING id INTO k;
            INSERT INTO provider_configurations(org_id,label,slug,kind,enabled)
                VALUES(o,'fixture','fixture','simulator',true) RETURNING id INTO cfg;
            INSERT INTO models(org_id,provider_id,upstream_name,public_id)
                VALUES(o,cfg,'text','fixture/text') RETURNING id INTO m;
            INSERT INTO project_models(org_id,project_id,model_id) VALUES(o,p,m);
            INSERT INTO provider_attempts(org_id,project_id,key_id,model_id,
                output_cap,timeout_ms,outcome,streaming,duration_ms,input_tokens,output_tokens)
                VALUES(o,p,k,m,32,450,'success',false,28,7,4),
                      (o,p,k,m,64,210,'cancelled',true,13,NULL,NULL);
        END $$""")
        sql("CREATE TABLE legacy_snapshot AS SELECT * FROM provider_attempts")
        run("migrate", "alembic", "upgrade", "0005_decisions")
        sql("""INSERT INTO gateway_requests(id,org_id,project_id,key_id,streaming,
            final_status,final_reason)
            SELECT gen_random_uuid(),org_id,project_id,key_id,false,'rejected','capacity'
            FROM legacy_snapshot LIMIT 1""")
        sql("CREATE TABLE request_snapshot AS SELECT * FROM gateway_requests")
        run("migrate", "alembic", "upgrade", "head")
        expect(200, 200)
        assert (
            sql("""SELECT count(*) FROM gateway_requests r JOIN request_snapshot s
            ON to_jsonb(r)=to_jsonb(s)""")
            == "3"
        )
        assert sql("SELECT count(*) FROM metered_attempts") == "0"
        sql("DROP TABLE request_snapshot")
        print(
            "0006_metering preserved all three requests including a zero-attempt rejection"
        )
        preserved = sql("""SELECT count(*) FROM provider_attempts a
            JOIN legacy_snapshot old ON (to_jsonb(a)-'ordinal'-'request_id'-'selection_reason'
                -'failure_category'-'upstream_status')=to_jsonb(old)
            JOIN gateway_requests r ON r.id=a.id AND a.request_id=r.id AND a.ordinal=1
            AND r.final_status=old.outcome AND r.final_reason='legacy'
            AND a.selection_reason='legacy' AND a.upstream_status IS NULL
            AND r.created_at=old.created_at AND r.streaming=old.streaming""")
        assert preserved == "2", preserved
        print(
            "Migration 0005 preserved both original attempts and request identities",
            flush=True,
        )
        sql("DROP TABLE legacy_snapshot")
        run("backend-checks", "pytest", "-v", "-s")
        # A synthetic operator exists only inside this disposable database. Supply
        # credentials via environment and stdin, never arguments or captured logs.
        target = sql("""SELECT m.org_id::text||'|'||m.attempt_id::text FROM metered_attempts m
            JOIN usage_events e USING(attempt_id) JOIN provider_attempts a ON m.attempt_id=a.id
            WHERE e.source='reported' AND a.outcome='success' AND e.revision=1
            AND a.input_tokens>=12 AND a.output_tokens>=2
            AND (SELECT count(*) FROM usage_events WHERE attempt_id=a.id)=1
            ORDER BY m.attempt_id LIMIT 1""")
        team, attempt = target.split("|")
        reviewer = "demo_reviewer"
        credential = secrets.token_hex(32)
        provision = f"""CREATE ROLE {reviewer} LOGIN PASSWORD '{credential}';
            GRANT SELECT ON adjustment_grants,metered_attempts,model_prices,gateway_requests,
                provider_attempts,budgets,budget_periods,budget_reservations,usage_events,
                token_settlements TO {reviewer};
            GRANT UPDATE(id) ON gateway_requests TO {reviewer};
            GRANT UPDATE(outcome,duration_ms,input_tokens,output_tokens)
                ON provider_attempts TO {reviewer};
            GRANT UPDATE(review) ON metered_attempts TO {reviewer};
            GRANT UPDATE(id) ON budgets TO {reviewer};
            GRANT UPDATE(spent,held,warned) ON budget_periods TO {reviewer};
            GRANT UPDATE(revision,desired,updated_at,applied) ON token_settlements TO {reviewer};
            GRANT INSERT ON usage_events TO {reviewer};
            INSERT INTO adjustment_grants VALUES('{team}','{reviewer}');"""
        subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                project,
                "-f",
                "docker-compose.yml",
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "nexus_migrate",
                "-d",
                "nexus",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            cwd=ROOT,
            env=env,
            input=provision,
            text=True,
            check=True,
            capture_output=True,
        )

        def correction(
            operator: str, tenant: str, event: str, apply: bool, expected: int
        ) -> None:
            runtime = env | {
                "APP_DB_PASSWORD": credential
                if operator == reviewer
                else env["APP_DB_PASSWORD"]
            }
            command = [
                "docker",
                "compose",
                "-p",
                project,
                "-f",
                "docker-compose.yml",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-e",
                "POSTGRES_USER=" + operator,
                "backend-checks",
                "python",
                "-m",
                "app.usage.adjust",
                "--org",
                tenant,
                "--attempt",
                attempt,
                "--expected-revision",
                "1",
                "--event-id",
                event,
                "--input-tokens",
                "12",
                "--output-tokens",
                "2",
                "--reason",
                "simulator_report",
                "--evidence-ref",
                "case-42",
                "--apply" if apply else "--dry-run",
            ]
            result = subprocess.run(
                command,
                env=runtime,
                cwd=ROOT,
                text=True,
                capture_output=True,
                timeout=45,
                check=False,
            )
            if expected == 200:
                assert result.returncode == 0 and json.loads(result.stdout)["simulated"]
            else:
                assert result.returncode and f"({expected})" in result.stderr

        correction("nexus_app", team, "denied", True, 403)
        correction(reviewer, str(uuid4()), "wrong-org", True, 403)
        correction(reviewer, team, "proof", False, 200)
        assert (
            sql("SELECT count(*) FROM usage_events WHERE attempt_id='" + attempt + "'")
            == "1"
        )
        correction(reviewer, team, "proof", True, 200)
        correction(reviewer, team, "proof", True, 200)
        correction(reviewer, team, "stale", True, 409)
        audit = sql(f"""SELECT count(*),max(revision),max(actor) FILTER (WHERE source='manual')
                   FROM usage_events WHERE attempt_id='{attempt}'""")
        assert audit == "2|2|demo_reviewer", audit
        assert (
            sql(f"""SELECT count(*) FROM usage_events
            WHERE attempt_id='{attempt}' AND source='manual'
            AND reason='simulator_report' AND evidence='case-42'""")
            == "1"
        )
        print(
            "Adjustment CLI: denied runtime and wrong tenant, preview, apply, replay, stale 409",
            flush=True,
        )
        compose("start", "recovery-worker")
        compose(
            "exec",
            "-T",
            "recovery-worker",
            "python",
            "-m",
            "app.usage.recover",
            "--once",
        )
        run("frontend-checks", "npm", "run", "lint")
        run("frontend-checks", "npm", "test")
        subprocess.run(
            ["node", "apps/frontend/tests/browser.mjs", origin, project],
            cwd=ROOT,
            env=env,
            check=True,
        )

        def sdk_checks(secret: str, outage: bool = False) -> None:
            # Share only Caddy's network namespace. Both SDKs use loopback TLS
            # and receive the disposable key and public CA via stdin.
            proxy = compose("ps", "-q", "frontend", capture=True)
            for image, command in (
                ("backend-checks", ["python", "-m", "tests.sdk_check"]),
                ("frontend-checks", ["node", "tests/sdk.mjs"]),
            ):
                result = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-i",
                        "--network",
                        "container:" + proxy,
                        project + "-" + image,
                        *command,
                    ],
                    check=False,
                    input=json.dumps({"ca": ca, "secret": secret, "outage": outage}),
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                if result.returncode:
                    # Never publish SDK exception text or request headers.
                    raise RuntimeError(f"{image} SDK check failed")
                print(result.stdout.strip(), flush=True)

        exercise(client, origin, compose, expect, env["JWT_SECRET"], sdk_checks)
        print("Phase 6 verification passed", flush=True)
    finally:
        compose("down", "--volumes", "--timeout", "15")


if __name__ == "__main__":
    main()
