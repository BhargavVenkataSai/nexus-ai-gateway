# Nexus AI Gateway

[![Foundation checks](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml/badge.svg)](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml)

Phase 6 supports JSON and streaming chat with exact models and versioned project routes. Both official OpenAI SDKs connect to the local simulator over HTTPS. Routing uses synthetic cost and measured simulator latency.

## Run locally

Use Docker Desktop in Linux mode with Compose v2 and Python 3.12. Run these commands from the repository root.

```sh
python scripts/init_env.py
docker compose up -d --build --wait
docker compose ps
```

Open [your account](https://localhost:8443/) or [gateway health](https://localhost:8443/status). Only the loopback HTTPS port is published. The health page checks three endpoints on load, every 30 seconds while active and on manual refresh. It uses the operating system's light or dark theme. PostgreSQL uses its own volume and never connects to a host database.

Caddy issues a local certificate. A browser without the local CA will warn. To check TLS without changing machine trust, copy the public CA certificate and use it for one request. Keep the private CA key inside the volume.

```sh
docker compose cp frontend:/data/caddy/pki/authorities/local/root.crt ./nexus-local.crt
curl --cacert nexus-local.crt https://localhost:8443/health/ready
```

If Windows curl reports unknown revocation status for this development CA, Python can verify the local certificate chain and hostname with the same public CA.

```sh
python -c "import ssl, urllib.request as u; print(u.urlopen('https://localhost:8443/health/ready', context=ssl.create_default_context(cafile='nexus-local.crt')).status)"
```

Use Compose HTTPS for identity. The Vite proxy below supports health checks only. The verification script checks the temporary CA with Python and uses an isolated Chrome context for the self-signed site. No script installs certificates into the OS.

### Try an account

1. Choose **Create account** and use a test address and a unique 12–128 character password.
2. Read the local mailbox from the project root. Replace the address below with the one you used. Open the returned link in a new tab, enter the password from that registration, select **Verify email** and sign in. Ignore links you did not request.

   ```sh
   docker compose exec -T backend python -m app.auth.inbox alice@example.org verify
   ```

3. Create an organization and project. Sign in from another browser profile to try session revocation. **Forgot password?** uses the same mailbox command with `reset` in place of `verify`. For API invitations, use `invite` with the recipient's verified account.

The mailbox stores the latest link per address and purpose in the backend container's temporary memory. Restarting that container clears it. Anyone with Docker access can read it. Use synthetic accounts, keep links private and request another challenge if needed. No external email is sent. Member administration, invitations, edits and archives are available through the [management API](docs/API_SPECIFICATION.md). Full administration screens are planned for Phase 7.

| Probe | Checks | Success | Dependency failure |
| --- | --- | --- | --- |
| /health/live | Process | 200 alive | Independent of both stores |
| /health/ready/access | Database and Alembic head | 200 ready | 503 unavailable |
| /health/ready | Access checks and Redis PING | 200 ready | 503 unavailable |

### Configuration and lifecycle

- The setup script creates an ignored .env and appends missing keys on upgrades. Run it again after Phase 1. It preserves existing values. The blank template documents the keys. Set NEXUS_PORT to a free port before starting if 8443 is occupied. Keep .env with the corresponding database volume. Changing a value alone does not rotate an initialized database password.
- The one-shot migrate service runs `alembic upgrade head` before API startup. To inspect the revision use `docker compose run --rm migrate alembic current`. Use `docker compose run --rm migrate alembic upgrade head` for a manual upgrade. The application role has read access to the version marker. The baseline creates no business tables.
- `docker compose down` stops the stack and keeps the PostgreSQL and local TLS volumes. Redis is ephemeral. Keep volume removal out of routine shutdown.
- This Compose file is development-only. Do not expose it publicly. Production configuration and release rehearsal belong to Phase 11.

## Try the simulator

Run `python scripts/init_env.py` before upgrading an existing setup. It appends independent random keys for project authentication and provider encryption. Keep those values with the database. Use synthetic data only.

1. Sign in and use your management bearer token to configure an enabled simulator. Discover its models, enable a model and grant it to a project. The [API walkthrough](docs/API_SPECIFICATION.md#simulator-setup) gives request bodies and paths.
2. Issue a project key for `models:read` and `chat:write`. Save the secret from the creation response privately. To replace a lost key, issue another and revoke the old one.
3. Use that key as the bearer at `https://localhost:8443/v1/models` and `https://localhost:8443/v1/chat/completions`. Use an exact name such as `demo/text`, or publish a [project route](docs/API_SPECIFICATION.md#project-routes) and request `route/support`. JSON replies carry `gateway.simulated=true`.
4. To stream, add `"stream":true,"stream_options":{"include_usage":true}` to the [chat example](docs/API_SPECIFICATION.md#simulator-setup). Expect a finish event, one usage summary and `[DONE]`. A missing marker means the response is incomplete.

For an automated walkthrough, the verification command below provisions disposable accounts and a scoped key, invokes both official SDKs over local HTTPS and checks a real stream disconnect and revokes the key while Redis is down. The suite includes a real-time stream lasting just over a minute.

## Simulator accounting demo

Run the [isolated verifier](scripts/verify.py) from a clean checkout. It generates disposable credentials, builds the locked images and exercises [the API demo](apps/backend/tests/test_demo.py). The test registers an owner, creates a project and issues a scoped key, discovers two simulator configurations, enables their models and publishes a two-tier route. A test-only transport returns 503 on the first call. The second succeeds. The rehearsal checks both attempt rows, the logical request, settlement, rate denial and a hard cap. Use the [walkthrough](docs/ENGINEERING_GUIDE.md#simulator-accounting-walkthrough) to repeat individual calls. All rates, token counts and USD figures are synthetic.

### Read a simulator receipt

Use your management token for the organization request endpoint, and the project key for chat. Under `/api/v1/organizations/{org_id}`, read `requests/{request_id}`, `budget` and `projects/{project_id}/budget`. Compare the attempt ordinals and signed costs with the two spent figures. Both balances track the same spend. Each price revision is in synthetic USD per million input and output units.

## Verify Phase 6

The browser harness uses installed Google Chrome, Node 26.15.1 on PATH and the locked frontend packages. Run `npm ci --engine-strict` in `apps/frontend` first on a clean checkout. Return to the repository root.

```sh
python scripts/verify.py
```

The local command and CI use the same isolated project with random credentials and an ephemeral port. The command builds from locked dependencies, runs lint, typing, tests and HTTPS checks, rehearses migration downgrade and upgrade, stops and restores both stores in turn and removes its temporary stack and volumes. It does not stop the development services.

Compose starts one `recovery-worker`. It checks PostgreSQL for expired holds and outstanding token updates every 60 seconds. Its health probe fails after three missed cycles. For a single pass in a running local stack, use `docker compose exec -T recovery-worker python -m app.usage.recover --once`. See [recovery and adjustments](docs/DATABASE_DESIGN.md#recovery-and-manual-reconciliation).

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
