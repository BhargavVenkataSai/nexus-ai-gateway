# Engineering guide

The working scope includes health, identity and tenancy. Later gateway sections remain study notes. See the [interview questions](INTERVIEW_PREPARATION.md).

## Trace a session

Start at `apps/frontend/src/services/account.ts`. A Web Lock serializes cookie changes across tabs. The API checks Origin and a non-simple header in `apps/backend/app/main.py`. In `app/api/accounts.py`, follow refresh from the separately committed counters through the user and family locks. Returning 401 before the replay transaction commits would undo the revocation. The concurrency test in `apps/backend/tests/test_identity.py` uses the winning response to prove that both credentials stop working after replay.

## Trace a role change

In `apps/backend/app/api/tenants.py`, follow scoped, modify and audit. Locking a single member row would let two owners both observe the other owner and leave simultaneously. Serializing on their shared organization row forces the second request to observe the committed change. Run `python scripts/verify.py` to exercise this with PostgreSQL as well as stale inviter authority and foreign cursors.

## 0 · Reason from one request

Start with the [sequence diagram](ARCHITECTURE.md), then trace the [demo request](API_SPECIFICATION.md) into the [ledger](DATABASE_DESIGN.md). A single client action can cause multiple billable upstream attempts. An attempt can finish after the client has disconnected. These facts explain why request status, usage and user-visible success require distinct records.

A modular monolith lets one team change authorization, routing and persistence together while keeping carefully defined boundaries. Separate services would let teams scale parts independently but would add network failure and coordination inside the request path. A small prototype using in-memory limits would miss the two-worker races central to this project. The [decision record](DECISIONS.md) and [verification plan](TESTING_STRATEGY.md) explain how to test the alternatives.

## 1 · Foundation

Follow a refresh from apps/frontend/src/HealthPage.tsx to services/health.ts. TanStack Query runs three asynchronous checks. A valid 503 means a dependency failed. A timeout, bad payload or network exception means the console could not verify the service. Showing these separately prevents a lost connection from looking healthy.

Read apps/backend/app/main.py and api/health.py. The general probe runs database and Redis checks concurrently within independent time limits. Access readiness deliberately skips Redis. The database check verifies the packaged migration head, since a successful connection alone cannot prove schema compatibility. The container's liveness probe avoids restarting a functional process during a data outage. Pools close during shutdown.

Read docker-compose.yml and scripts/verify.py alongside .github/workflows/foundation.yml. The test stack runs with a unique project name, separate secrets, ports and volumes. It can downgrade its baseline and stop stores without disturbing developer data. This uses more disk and time than simulated tests but checks real network and migration behavior. During local setup Docker Hub interrupted downloads. Retrying individual layers with the same verified digests preserved the pinned versions.

## 2 · Identity and tenants

Study auth, organizations and migrations. A signed token identifies a session. Current membership answers what the user may do. Refresh rotation consumes one database record and creates the next under lock. Purely stateless roles reduce reads but delay revocation. Practice changing a role during an active session and racing two refresh calls. Review the [role matrix](SECURITY.md). With Redis down, let the ten-minute JWT expire. Use the existing refresh cookie with CSRF protection to rotate through PostgreSQL. List personal sessions, revoke one by its stable family ID and verify that a new login stays blocked.

## 3 · Keys and providers

Study providers, auth and gateway. A random gateway secret can be verified by comparing digests. A provider secret must be recoverable for outbound calls and needs separate encryption and rotation. A vendor SDK per provider can simplify specialized features but may hide retries and complicate uniform deadlines. Feed each adapter missing usage and unsupported parameters and inspect its typed output. Test the public interface with the official clients. Both output cap names must produce the same internal request when supplied separately.

## 4 · Async transport

Study gateway, providers and api. Awaiting network I/O lets the event loop run other tasks. CPU-heavy work still blocks it. A shared HTTP client reuses sockets. A bounded semaphore limits active work while a queue timeout bounds waiting. Each concurrent database task owns its session. Buffering entire answers simplifies errors but adds latency and memory pressure. Cancel a stream mid-frame and verify cleanup returns capacity. Compare an active two-minute stream with a stalled stream sending heartbeats. The first-token timer bounds initial waiting, the idle timer detects a stall and the maximum total prevents endless work. Request usage explicitly with stream_options.include_usage. For JSON, a 60-second attempt timer covers the entire response, including partial reads. Resolve model overrides before route settings and server defaults. A pinned model uses its own overrides without requiring a route.

## 5 · Routing and failure

Study routing and gateway. Retries spend time and can repeat work. Jitter spreads retries, a deadline limits their cost and a circuit breaker temporarily stops traffic to a failing destination. One leased probe tests recovery. Local breaker state is simpler but lets each replica probe independently. Simulate a late success from an older circuit generation and explain why it cannot close the current circuit. Count client POSTs separately from upstream attempts. A terminal retry-suppression header helps only when a client receives it. Disable automatic SDK retries to cover lost responses.

## 6 · Distributed admission and money

Study rate_limiting, budgets, usage and migrations. For each bucket compute available = min(capacity, previous + elapsed × refill). A read followed by a separate write lets two workers spend the same token. One Redis script makes the group decision atomic. Redis and PostgreSQL still commit independently. Logical RPM can remain spent after a budget denial. Token quotas reconcile per attempt. Reserving 100 and using 35 returns up to 65 tokens once. A versioned receipt protects a refund retried after a lost acknowledgment. Freeze the Lua timestamp only in test fixtures and use real Redis time for expiry.

For money, reserve in a short SQL transaction, make the slow provider call outside that transaction and settle in a second one. A unique event and locked state transition tolerate a repeated delivery. Holding locks during generation would serialize unrelated traffic. Releasing every expired hold would hide possible bills. Work through the [concurrent example](DATABASE_DESIGN.md) and simulate a crash at each boundary.

A recovery scan can settle an estimate while a real result is still in transit. If the estimate was USD 0.007 and the confirmed cost is USD 0.004, append USD −0.003 against the same attempt and month. Both budgets change without reopening either hold. Study the scheduled recovery worker and the audited adjustment command together. Use this example in the Phase 6 portfolio walkthrough.

## 7 · Dashboard

Study frontend/src/layouts, pages, features and services alongside backend/app/api and usage. A query key includes organization, project, range and filters. The server still checks each request. One global cache without tenant keys risks stale disclosure. Derive totals from the correct request or attempt grain. Verify an initial load, a genuine zero, a failed fetch and a tenant switch look distinct.

## 8 · Playground

Study frontend/src/hooks and features plus the backend gateway. A transport read may contain part of a UTF-8 character or several events. Incremental decoding and frame parsing keep display correct. Give each comparison request its own cancellation signal and accounting. A single combined call simplifies UI state but couples cancellation and failures. Interrupt one side and inspect both ledgers.

## 9 · Observability

Study observability and infrastructure. Metrics answer how often an outcome occurs. Traces show where an individual call spent time. Logs explain sanitized decisions. Arbitrary labels multiply time series and can expose private data. Use bounded dimensions and authorized SQL for tenant drill-down. Disable the exporter to check that inference still completes.

## 10 · Hardening

Study both apps' tests and scripts. Fixtures reproduce failure deterministically. Real stores reveal locks and atomicity issues that fakes miss. Browser tests catch integration problems at higher execution cost. Compare a direct mock baseline with gateway timing and inspect queue time before attributing delay to provider latency.

## 11 · Release rehearsal

Study .github/workflows, Dockerfiles, README and runbooks. Build from pinned inputs and upgrade a disposable previous schema. Restoring data also requires decryption keys and current revocations. A snapshot alone cannot prove recovery. Rehearse restoration off the live network and measure how much data and time the exercise costs.
