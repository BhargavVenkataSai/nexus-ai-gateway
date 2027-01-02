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
        assert "recovery-worker" not in default
        config = json.loads(
            compose("--profile", "recovery", "config", "--format", "json", capture=True)
        )
        worker = config["services"]["recovery-worker"]
        assert worker["profiles"] == ["recovery"] and worker["scale"] == 0
        compose(
            "build",
            "backend-checks",
            "frontend-checks",
            "backend",
            "frontend",
            "migrate",
        )
        compose("up", "-d", "--wait", "--wait-timeout", "120")
        active = compose("ps", "--all", "--services", capture=True).splitlines()
        assert "recovery-worker" not in active
        print(
            "Recovery worker: profile=recovery, scale=0, default=absent, containers=0",
            flush=True,
        )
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
        run("migrate", "alembic", "upgrade", "head")
        expect(200, 200)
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
        print("Phase 5 verification passed", flush=True)
    finally:
        compose("down", "--volumes", "--timeout", "15")


if __name__ == "__main__":
    main()
