# Nexus AI Gateway

[![Foundation checks](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml/badge.svg)](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml)

Phase 1 delivers a working health console, a FastAPI service, migration checks and isolated PostgreSQL and Redis services. Identity, provider calls, routing and billing are future phases. No provider account is required.

## Run locally

Use Docker Desktop in Linux mode with Compose v2 and Python 3.12. Run these commands from the repository root.

```sh
python scripts/init_env.py
docker compose up -d --build --wait
docker compose ps
```

Open [the local health console](https://localhost:8443). Only the loopback HTTPS port is published. The UI checks three endpoints on load, every 30 seconds while active and on manual refresh. It uses the operating system's light or dark theme. The PostgreSQL container has its own volume and never connects to a host database.

Caddy issues a local certificate. A browser without the local CA will warn. To check TLS without changing machine trust, copy the public CA certificate and use it for one request. Keep the private CA key inside the volume.

```sh
docker compose cp frontend:/data/caddy/pki/authorities/local/root.crt ./nexus-local.crt
curl --cacert nexus-local.crt https://localhost:8443/health/ready
```

Alternatively use the development server below for browser work. The verification script trusts only the temporary stack's CA for its local checks. No script installs certificates into the OS.

| Probe | Checks | Success | Dependency failure |
| --- | --- | --- | --- |
| /health/live | Process | 200 alive | Independent of both stores |
| /health/ready/access | Database and Alembic head | 200 ready | 503 unavailable |
| /health/ready | Access checks and Redis PING | 200 ready | 503 unavailable |

### Configuration and lifecycle

- The setup script creates an ignored .env once, using independent random secrets. The blank template documents its keys. Set NEXUS_PORT to a free port before starting if 8443 is occupied. Keep .env with the corresponding database volume. Changing a value alone does not rotate an initialized database password.
- The one-shot migrate service runs `alembic upgrade head` before API startup. To inspect the revision use `docker compose run --rm migrate alembic current`. Use `docker compose run --rm migrate alembic upgrade head` for a manual upgrade. The application role has read access to the version marker. The baseline creates no business tables.
- `docker compose down` stops the stack and keeps the PostgreSQL and local TLS volumes. Redis is ephemeral. Keep volume removal out of routine shutdown.
- This Compose file is development-only. Do not expose it publicly. Production configuration and release rehearsal belong to Phase 11.

## Verify the complete foundation

```sh
python scripts/verify.py
```

The local command and CI use the same isolated project with random credentials and an ephemeral port. The command builds from locked dependencies, runs lint, typing, tests and HTTPS checks, rehearses migration downgrade and upgrade, stops and restores both stores in turn and removes its temporary stack and volumes. It does not stop the development services.

The `recovery-worker` service is a disabled Phase 1 declaration. Compose omits it by default, the recovery profile sets its scale to zero and its command refuses to run. It has no credentials or network access. Recovery logic remains scheduled for Phase 6.

### Audit the source and history

From a full clone with [Gitleaks 8.30.1](https://github.com/gitleaks/gitleaks/releases/tag/v8.30.1) on PATH, run `python scripts/audit.py`. Alternatively pass `--gitleaks` and the executable path. The script checks the project, package, Docker and workflow Node pins, documentation image paths and the access readiness route. It scans the current contents of tracked files and Git history reachable from all local refs with redaction enabled. CI fetches full history and verifies the scanner checksum. A clean scan cannot rule out every possible credential.

## Work on individual components

The pinned containers need no system-wide Node or database installation. For host development use Node 26.15.1 as specified in .node-version, Python 3.12 and uv 0.14.0. Check `node --version` in the active shell before running npm. The following commands assume the development stack is running for the Vite proxy.

```sh
cd apps/backend
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -m "not integration"
cd ../frontend
npm ci --engine-strict
npm run lint
npm test
npm run build
npm run dev
```

The local Vite proxy targets the default HTTPS port. It accepts Caddy's development certificate only for that fixed localhost target. Full integration tests run in Compose with private store networking.

## Project guide

See [implementation milestones](docs/IMPLEMENTATION_PLAN.md), [architecture](docs/ARCHITECTURE.md), [engineering notes](docs/ENGINEERING_GUIDE.md), [security](docs/SECURITY.md) and [verification evidence](docs/PROGRESS.md).
