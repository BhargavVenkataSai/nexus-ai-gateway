# Progress and evidence

## Phase 0 · Planning for review

**Phase 0 approved.** See the Phase 1 record below for implementation evidence.

### Initial inspection

The workspace at `D:\Nexus AI Gateway` was empty, including hidden files. No Git working tree, repository instructions, code, dependency manifests, lockfiles, tests, Compose files, environment template, CI or other project configuration existed. No active virtual-environment or matching database and gateway configuration variable names appeared in the inspected shell. No secret values were read for setup.

| Observation | Evidence from local shell | Implication |
| --- | --- | --- |
| Windows and shell | Windows NT 10.0.26300.0, PowerShell 7.6.9 | Use Windows-compatible setup commands. |
| Git | 2.47.1.windows.1, status reports no repository | Initialize only in Phase 1. |
| Python | python reports 3.12.10, py -0p reports no installed interpreters | Use the resolved python executable for the future virtual environment. |
| Frontend | Node v23.11.0, npm 11.12.1 | Prefer Node 26 LTS. Use Node 24 only after a documented compatibility failure. Existing global packages do not establish project dependencies. |
| Containers | Docker CLI 28.3.3, Compose v2.39.2-desktop.1 | Server query failed. The dockerDesktopLinuxEngine named pipe was missing. No engine startup attempted. |
| Store clients | psql and redis-cli were absent from PATH | Use Compose-managed tools in Phase 1. Actual server availability was not established. |

Read-only inspection included `Get-Location`, `Get-ChildItem -Force`, `git status --short`, `rg --files -g AGENTS.md`, `Get-Command` for tool discovery, version queries for Git, Python, Node, npm, Docker and Compose, `py -0p`, `npm.cmd list --global --depth=0` and `docker version --format '{{.Server.Version}}'`. No repository diff is available before initialization.

### Files created

| File | Planning output |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Functional and quality requirements, deployment and sequence diagrams, service responsibilities, routing and outage behavior |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Ordered phases, review gate, foundation steps, exit criteria and risks |
| [DATABASE_DESIGN.md](DATABASE_DESIGN.md) | ER diagram, key constraints, access paths, concurrency, retention and recovery |
| [API_SPECIFICATION.md](API_SPECIFICATION.md) | Proposed management and inference contracts, status mapping, examples and stream semantics |
| [SECURITY.md](SECURITY.md) | Role matrix, authentication, threat mitigations and residual risks |
| [TESTING_STRATEGY.md](TESTING_STRATEGY.md) | Test matrix, failure cases, 16-step acceptance rehearsal and measurement method |
| [DECISIONS.md](DECISIONS.md) | Assumptions, alternatives, trade-offs and official references |
| [ENGINEERING_GUIDE.md](ENGINEERING_GUIDE.md) | Design reasoning and planned phase-by-phase study guide |
| [INTERVIEW_PREPARATION.md](INTERVIEW_PREPARATION.md) | Walkthrough, interview questions and demonstrations |
| PROGRESS.md | Inspection results, verification scope and next review |

### Verification and remaining work

Ran an inline `python -B -` documentation check with markdown-it-py and the standard library against the supplied brief. The workspace contained exactly the ten requested files. Markdown parsing found 16 consistently shaped tables and 43 valid local links. All four JSON examples parsed and the illustrated token and price arithmetic matched. The three Mermaid blocks passed structural checks, including coverage of the 19 requested core entities. The roadmap and guide cover phases 0–11 and the acceptance table covers steps 1–16. Diagrams have not been visually rendered.

Initial documentation checks are separate from application tests. No backend, frontend, database, browser, security, load or live integration results exist. No deployment readiness claim is made.

## Phase 0 · First review revisions

All ten documents listed above were revised. The existing defaults were retained apart from the runtime preference and the changes below. Decision numbers refer to the [decision record](DECISIONS.md).

| Review item | Recorded decision | Planned verification |
| --- | --- | --- |
| Late provider reports | ADR 07 applies signed corrections to both original periods | Phase 6 race, replay and month-boundary tests |
| Long streams | ADR 08 splits first-token, idle and maximum-total timeouts | Phases 4–5 sustained output, stalls and fallback |
| SDK compatibility | ADR 09 normalizes both token cap names and opt-in streamed usage | Phases 3–4 official Python and JavaScript client tests |
| Stacked retries | ADR 10 uses the terminal retry header and disables client retries for transport failures | Phase 5 count client requests and dispatches |
| Deterministic time | ADR 11 separates injected Lua test time from Redis TIME and real TTL checks | Phases 2 and 6 isolated Redis fixtures |
| Logout and revocation | ADR 12 keeps PostgreSQL-only paths reachable when Redis fails | Phases 1–3 probe, ingress and authorization checks |
| Token precharge | ADR 13 refunds unused tokens with replay protection | Phase 6 test refunds, overages and outage recovery |
| Recovery and adjustments | ADR 14 specifies the worker schedule and restricted adjustment CLI | Phase 1 process contract and Phase 6 recovery and audit tests |
| Early CI | ADR 15 moves baseline GitHub Actions to Phase 1 | Verify both stacks on push and pull request |
| Node | ADR 02 prefers Node 26 LTS with conditional fallback | Phase 1 dependency, build and test matrix |
| Portfolio release | ADR 16 plans a local v0.1.0-demo tag after Phase 6 | Clean API walkthrough and passing phase gates |

### Review verification

Read the workspace with `Get-ChildItem -Force`, `Get-Content` and `rg`. Checked the official Node release table, Chat Completions reference, SDK retry handling and Redis TIME documentation cited in the decision record. Ran an inline `python -B -` Markdown and JSON validation against the original brief. All ten documents, 17 tables, 50 local links, four JSON examples, 16 decision headings, 19 required entities, 12 phase entries and 16 acceptance steps passed the structural checks. The three Mermaid blocks were checked structurally only. Verified timeout fields, retry header and demo tag consistency and recalculated the example corrections and refund.

No SDK calls, runtime compatibility checks, hosted CI, recovery runs or application tests were performed. The Docker engine and Node environment still need attention when Phase 1 is authorized.

## Phase 0 · Second review revisions

All ten planning files were updated. The following decisions supersede earlier review notes where they differ.

| Decision | Affected documents | Required evidence in later phases |
| --- | --- | --- |
| ADR 15 permits a private GitHub remote and project pushes starting in Phase 1. Deployment and public releases remain excluded. | IMPLEMENTATION_PLAN, DECISIONS, SECURITY, TESTING_STRATEGY | Confirm owner and private visibility, check outgoing history and record the passing hosted run URL and commit SHA. |
| ADR 12 keeps refresh available through PostgreSQL during Redis outages. Login stays blocked. | API_SPECIFICATION, ARCHITECTURE, DATABASE_DESIGN, SECURITY, DECISIONS, TESTING_STRATEGY | Expire an access JWT, rotate with CSRF and reuse checks, then revoke a key. Test concurrent replay and database failure. |
| ADR 17 adds GET /api/v1/me/sessions for the caller's active families. | API_SPECIFICATION, DATABASE_DESIGN, SECURITY, ARCHITECTURE, DECISIONS, TESTING_STRATEGY | Check safe fields, stable IDs, cursor isolation, current-session flag and deletion by listed ID. |
| ADRs 08 and 18 set a 60-second JSON attempt default and 30-second first-token default with independent per-model overrides. | API_SPECIFICATION, DATABASE_DESIGN, ARCHITECTURE, IMPLEMENTATION_PLAN, DECISIONS, TESTING_STRATEGY | Verify routed and pinned calls, fallback, override reset and clipping to the remaining total. |

ENGINEERING_GUIDE and INTERVIEW_PREPARATION now cover the revised CI, session and timing scenarios.

### Second review verification

Inspected the workspace with `Get-ChildItem -Force`, `Get-Content` and `rg`. Rechecked the linked official session and GitHub Actions guidance. Reran the inline `python -B -` documentation validation. It found only the ten requested documents. All 50 local links resolved, 18 decision headings were consecutive, 18 tables had consistent columns and five JSON examples parsed. The checks covered the session field allowlist and lifetime, timeout keys and values, access readiness path, private CI requirement, example arithmetic, 19 core entities, 12 phase entries and 16 acceptance steps. Three Mermaid blocks passed structural checks only.

At the close of Phase 0 no runtime or hosted checks had run.

## Phase 1 · Foundation

**Phase 1 review.** Local validation and the initial hosted run passed. Phase 2, public releases and deployment remain excluded.

### Hosted verification

The [first hosted run](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/51942630791) passed every step for commit `c682345730da2394dd9a4640b748c346e211601a`. The initial staged snapshot contained 53 files. Path checks, local credential matching, credential patterns and `git diff --cached --check` passed before the private push.

An additional Chrome check exposed a TLS hostname mismatch in the Vite proxy when previewing on 127.0.0.1. Setting changeOrigin to true forwards the correct localhost target. Repeated desktop and 390-pixel mobile checks showed three healthy services. The [Foundation workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml) now writes the exact tested SHA and run link into each successful job summary so the follow-up revision can be verified independently.

- Initialized main and verified the owner and private visibility of BhargavVenkataSai/nexus-ai-gateway.
- Added FastAPI health routes, connection lifecycle, configuration, baseline migration, tests and uv.lock under apps/backend. Added the React health console, Vite, TypeScript, ESLint, Vitest and package-lock.json under apps/frontend.
- Added Dockerfiles, docker-compose.yml, infrastructure/postgres/01-runtime.sh, scripts, .github/workflows/foundation.yml, environment template, ignores, runtime pins, README and updates to the ten design documents.
- Detected a running PostgreSQL 18 Windows service. Nexus uses a separate PostgreSQL 18.7 volume and Redis 7.4.12 without host database ports. See ADR 02 for the stable runtime choices.

### Commands and results

| Command | Observed result |
| --- | --- |
| `uv sync --project apps/backend --python 3.12` and `npm ci --engine-strict --prefer-offline --no-fund` | Installs passed, npm reported no known vulnerabilities. Both lockfiles checked for prereleases. |
| `ruff format --check .`, `ruff check .`, `mypy`, `pytest -q -m "not integration"` | Formatting, lint, strict types and eight backend unit tests passed |
| `npm run lint`, `npm test`, `npm run build` | Lint, three Vitest tests, TypeScript and production build passed |
| `python scripts/init_env.py`, `docker compose config --quiet`, `docker compose up -d --wait --wait-timeout 90` | Ignored local credentials created and four services healthy |
| `python scripts/verify.py` | Locked builds, both stacks' lint and types, nine backend tests including real stores, three frontend tests, HTTPS, migrations and outages passed. Temporary volumes removed. |

Liveness, access and general readiness returned 200/200/200 normally, 200/503/503 after downgrade or PostgreSQL shutdown and 200/200/503 during Redis loss. Each recovery restored all three. Docker Hub interrupted downloads until BuildKit fetched the same pinned layers. A test initially captured HTTPX client logs alongside server logs. The corrected test targets the server logger. The local TLS issuer remains outside system trust. No browser end-to-end or production readiness claim is made.
