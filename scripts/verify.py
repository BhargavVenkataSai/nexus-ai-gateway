"""Rehearse the foundation in an isolated, disposable Compose project."""

import json
import os
import secrets
import ssl
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    # Never target the developer stack. Compose allocates a loopback port for this run.
    project = "nexus-check-" + uuid4().hex[:12]
    env = dict(os.environ, NEXUS_PORT="0")
    for key in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "REDIS_PASSWORD"):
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
        compose(
            "build",
            "backend-checks",
            "frontend-checks",
            "backend",
            "frontend",
            "migrate",
        )
        compose("up", "-d", "--wait", "--wait-timeout", "120")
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
            assert page.status == 200 and b'id="root"' in page.read()
            assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        expect(200, 200)
        run("backend-checks", "ruff", "format", "--check", ".")
        run("backend-checks", "ruff", "check", ".")
        run("backend-checks", "mypy")
        run("backend-checks", "pytest", "-q")
        run("frontend-checks", "npm", "run", "lint")
        run("frontend-checks", "npm", "test")
        run("migrate", "alembic", "downgrade", "base")
        expect(503, 503)
        run("migrate", "alembic", "upgrade", "head")
        expect(200, 200)
        compose("stop", "redis")
        expect(200, 503)
        compose("start", "redis")
        expect(200, 200)
        compose("stop", "postgres")
        expect(503, 503)
        compose("start", "postgres")
        expect(200, 200)
        print("Foundation verification passed", flush=True)
    finally:
        compose("down", "--volumes", "--timeout", "15")


if __name__ == "__main__":
    main()
