# Nexus AI Gateway implementation plan

**Phase 2 approved. Phase 3 only.** Work on `phase-3` covers project keys, encrypted simulator settings, model grants, offline adapter fixtures and pinned JSON calls. Use the existing GitHub repository for CI. Keep the branch unmerged pending approval. No live or paid inference, deployment, releases or Phase 4 work.

## Review map

1. Check [architecture and requirements](ARCHITECTURE.md) and [proposed defaults](DECISIONS.md).
2. Review [permissions and threats](SECURITY.md), [schema and accounting](DATABASE_DESIGN.md) and [HTTP behavior](API_SPECIFICATION.md).
3. Check the [test plan and acceptance walkthrough](TESTING_STRATEGY.md), [engineering guide](ENGINEERING_GUIDE.md) and [interview questions](INTERVIEW_PREPARATION.md).
4. Compare the proposal with the [actual workspace and verification record](PROGRESS.md).

## Delivery sequence

Work in order. The exit evidence column identifies the most important phase-specific checks in addition to the common gate. Later rows describe future work only.

| Phase | Deliverable and primary locations | Exit evidence |
| --- | --- | --- |
| 0 · Planning | Ten planning files in docs, inspection, architecture and ER diagrams, contracts, risks, decisions and learning notes | Check document links, examples, acceptance coverage and scope. Present to reviewer and wait. |
| 1 · Foundation | Git, runtime locks, apps, local Compose, scheduled worker contract, environment template, GitHub Actions and health UI/API | Clean builds, passing hosted GitHub Actions run for the reviewed commit with lint, types and tests, migration baseline, independent readiness probes and secret-free tracked files |
| 2 · Identity and tenancy | auth, organizations, db, migrations, security dependencies, invitation and recovery delivery adapter, authentication views | Register through verification and recovery, test role matrix, session discovery, concurrent refresh reuse, refresh after JWT expiry, logout and revocation during Redis outages, final-owner protection and tenant isolation |
| 3 · Keys and providers | Project keys, configuration encryption, catalog, provider adapters, explicit simulator, pinned non-streaming v1 endpoints | One-time key, restricted model listing, expiry, key revocation after outage refresh, pinned model JSON timeouts, four provider fixture suites and official OpenAI SDK JSON and token cap tests. Gate live dispatch until controls land. |
| 4 · Gateway transport | gateway, provider pooling, strict validation, error mapping, bounded streaming and cancellation | Official SDK stream options, model-specific first-token limits, idle and total limits, long streams, malformed frames, disconnect cleanup and capacity recovery |
| 5 · Reliability | routing, policy revisions, fallback tiers, Redis breakers, latency and health tracking | Five strategy tests, per-candidate JSON and stream timeout overrides, one leased probe across workers, SDK retry suppression, bounded retry and fallback before commitment only |
| 6 · Limits and accounting | Redis limits, token refunds, pricing, holds, recovery worker, audited adjustment CLI and API demo | Race, replay, recovery, late correction and refund checks. Rehearse and tag the portfolio milestone below. |
| 7 · Dashboard | React layouts, identity integration, organization, projects, members, keys, providers, models, routes, budget, overview, analytics, logs, audit and health pages with backing APIs | Real API mutations and aggregates, role denials, cache reset on tenant change, pagination, responsive layouts, themes and keyboard checks |
| 8 · Playground | Model selector, messages, parameter validation, streamed output, cancellation, usage and side-by-side comparison | Two independent billed calls, one cancellation leaves the other running, failure and estimated cost states visible |
| 9 · Observability | observability, infrastructure/prometheus, infrastructure/grafana, trace export and Compose additions | Trace a simulated fallback, inspect metrics and Grafana panels, verify redaction, bounded labels and graceful exporter failure |
| 10 · Hardening | Backend and frontend regression suites, Playwright, Locust, security and accessibility review | Full acceptance run with isolated fixtures, outage and recovery tests, measured load report with environment and raw evidence, resolved blocking defects |
| 11 · Release documentation | Extend existing CI with release verification, production configuration, image and dependency scans, migration, backup and recovery runbooks, README and portfolio walkthrough | Clean local rebuild, hosted CI evidence, restore rehearsal, shutdown test, documented limitations and reproducible demo. External deployment excluded. |

## Phase 6 portfolio milestone

After the Phase 6 gate passes, tag the verified commit locally as `v0.1.0-demo`. Include a short README, SDK or CLI walkthrough, synthetic prices, explicit demo labels and captured test results. Rehearse registration, project key issuance, two simulated providers, routing, fallback, limits, hard budget denial and settlement from a clean checkout. Expose attempt and balance evidence through scoped API reads by Phase 6. No dashboard or telemetry stack is needed for this milestone. Keep Phase 7–11 and live integrations listed as pending. Publishing or deploying remains separate.

## Phase 1 work order

1. Initialize Git in the workspace containing the planning documents. Add ignores before secrets. Create or connect the project's private GitHub repository and verify its owner, target URL and private visibility before pushing. Keep credentials out of the URL. Add monorepo paths as needed.
2. Resolve Docker engine availability and verify the Linux context. Prefer Node 26 LTS and a Python 3.12 virtual environment. Check package engines, peers, native modules and clean install, build and test results. Use Node 24 LTS only for a documented incompatibility, then retest and align local, container and CI versions. Lock compatible versions without global runtime changes where feasible.
3. Add minimal FastAPI lifespan management, validated settings, non-secret logging, correlation IDs, async PostgreSQL and Redis connectivity, migration scaffolding, liveness, general readiness and PostgreSQL-only access readiness for refresh, session discovery, logout and revocations with independent ingress routing. Use a blank baseline if migration tooling requires one. Business tables begin in their owning phases.
4. Add the strict Vite React shell and typed health query with real loading, degraded and retry states. Set up Tailwind, accessible controls, lint, Vitest and React Testing Library. Defer heavy features until first use.
5. Wire local Dockerfiles and Compose with health checks, non-root application users, private store ports, database persistence and graceful shutdown. Keep development overrides separate from production settings. Document startup, test and shutdown commands and placeholder-only .env.example. Document the dedicated backend-image worker, restart policy, minute cadence and health signal. Keep it disabled until Phase 6 supplies the [recovery and adjustment commands](DATABASE_DESIGN.md).
6. Add GitHub Actions for pushes and pull requests with Python lint and types, Pytest, frontend lint, TypeScript, Vitest and production builds. Use disposable PostgreSQL and Redis for integration checks. Start with real foundation tests. Add regression jobs as new features arrive.
7. Reproduce from a clean install. Verify lint, Python types, TypeScript, unit tests, readiness transitions, versioned migrations, production frontend build and container smoke tests. Record actual outcomes and any unresolved prerequisite before proposing Phase 2.
8. Check the commit and outgoing history for secrets. Push the reviewed branch to the verified private remote. Require a successful hosted GitHub Actions run covering every required job for that commit. Record the commit SHA, run URL and results in the phase evidence. On failure fix and push again. Local checks alone cannot close the gate. Do not deploy, publish packages or create a public release.

## Cross-phase rules

- Security, redaction, audit writes, tenant filters and tests ship with their respective features. Phase 10 retests them. In Phase 2 throttle refresh in PostgreSQL and login in Redis. Generalize the Redis limiter in Phase 6. Capture attempt metadata in Phases 3–5 before adding monetary settlement. Use mock-only traffic until rate, budget and recovery gates pass.
- Each phase requires functioning scope, relevant executed tests and regressions, lint and type checks, applicable migration upgrade and recovery checks, live API wiring for delivered screens, no known critical security issues and current documentation. A failed or unavailable check leaves the gate open. Resolve defects before advancing.
- Update PROGRESS after every phase with files changed, exact commands, outcomes, issues, decisions and remaining work. Update engineering and interview notes with actual source paths, failure cases and alternatives. Mark mocked, unverified and incomplete integrations explicitly.
- Keep application services independent of CI. From Phase 1 onward, run each automated phase gate in GitHub Actions and provide matching local commands. Record manual reviews separately. Expand with SDK tests, Playwright, dependency and secret checks, image scans and release verification as the corresponding work lands. Never put live provider credentials in test jobs.

## Principal delivery risks

| Risk | Earliest checkpoint | Response |
| --- | --- | --- |
| Docker daemon unavailable or unsupported Node | 1 | Restore local prerequisites and verify clean installs before feature work. |
| Private remote inaccessible or hosted checks blocked | 1 | Verify repository ownership, private visibility and Actions availability. Keep the gate open until hosted checks pass without enabling paid resources. |
| Session or tenant boundary failure | 2 | Block feature progression on authorization matrix failures. |
| Vendor drift or ambiguous stream failure | 3–5 | Maintain provider fixtures and reject unknown options. Preserve dispatch and commit boundaries. |
| Redis outage, retry storm or budget contention | 5–6 | Bound attempts and queues, deny unsafe admissions, measure lock wait and rehearse recovery. |
| UI and ledger totals disagree | 7–9 | Compare known synthetic attempts with SQL totals and charts, including retries and cancellations. |
| Portfolio demo mistaken for live validation | 10–11 | Label simulated data in every view and report only executed measurements. |

**Review gate.** Stop after the Phase 3 evidence in PROGRESS.md. Merging and starting Phase 4 require approval.
