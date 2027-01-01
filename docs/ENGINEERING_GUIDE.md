# Engineering guide

Run `alembic heads` in the backend environment. Expect only `0006_metering (head)`, following `0005_decisions`. The verifier upgrades a populated database through both revisions. A pre-rebase development database already stamped with the old 0006 revision has a different schema. Use a fresh isolated database for this branch and retain existing volumes until their data is backed up and migrated.

Trace a budget rejection through [admission](../apps/backend/app/gateway.py) and [request detail](../apps/backend/app/api/metering.py). A failed budget transaction rolls back. A definitive quota denial releases both committed holds without a Redis refund or provider dispatch. A successful admission inserts the provider row and records intent in one transaction. The request result stays separate from accounting corrections.

## Simulator accounting walkthrough

1. Run `python scripts/verify.py` from the root with Docker, the pinned Node version and Chrome available. The [test fixture](../apps/backend/tests/test_demo.py) uses the local registration mailbox, a fresh organization, project and key, then grants two configured simulators. Only the test fixture can force the initial 503.
2. For a manual exercise use the [catalog and keys](API_SPECIFICATION.md#simulator-setup) and [route example](API_SPECIFICATION.md#project-routes). Choose one retry-free candidate per tier. Publish simulator prices of 1 input and 2 output USD per million. Set the project request bucket to capacity 1 and the token bucket to 100. Set refill to 1 per minute for both.
3. Send a chat with one user message of eight ASCII bytes and an output cap of 2. The adapter adds four input units. A successful response costs (12 + 2 times 2) / 1000000, or USD 0.000016. Inspect `GET O/requests/{id}` using the management bearer. A confirmed pre-content simulator 503 gets zero usage. Fallback spends only the second attempt's USD 0.000016. The two attempts consume one project RPM and two independent token reservations.
4. Check both monthly budget endpoints. Each shows spent USD 0.000016 and held zero. A second request before refill returns 429. Set the project hard cap to the current spend. The next admission returns 403 before simulator I/O. Restore the previous configuration after a manual exercise.
5. To rehearse a restart, follow [the lease tests](../apps/backend/tests/test_metering.py). They interrupt real database transactions at durable boundaries and expire only the fixture leases. Use [the worker](../apps/backend/app/usage/recover.py) to compare unsent and uncertain work. PostgreSQL events remain authoritative if Redis is down. A lost Redis receipt requires review.

## Trace a simulator route

Start at [publication and ordering](../apps/backend/app/routing.py). Follow a project grant through [admission](../apps/backend/app/api/inference.py), [shared health](../apps/backend/app/breaker.py) and [dispatch](../apps/backend/app/gateway.py). A tier sorts before every score. Priority uses rank. Cost multiplies the input estimate plus twice the output cap by one for compact and two for text. Latency tries unsampled candidates first within their tier, then uses the successful first-output moving average. Redis puts recent failures last for 30 seconds. A success clears the penalty. Availability prefers closed circuits to probes. Weighted order draws an exponential sample per candidate with its weight as rate. The permutation has no duplicates. Stable IDs break rank ties.

A model override takes precedence over the policy and server timers. Backoff and output share the ingress deadline. The simulator uses an in-memory HTTPX transport. Local capacity covers one active attempt through cleanup. The lease coordinates probes across processes. Read the history by request_id and ordinal to distinguish a retry from a model change.

The working scope includes health, identity, tenancy and simulator-only JSON and SSE inference. Later gateway sections remain study notes. See the [interview questions](INTERVIEW_PREPARATION.md).

## Trace a session

Start at `apps/frontend/src/services/account.ts`. A Web Lock serializes cookie changes across tabs. The API checks Origin and a non-simple header in `apps/backend/app/main.py`. In `app/api/accounts.py`, follow refresh from the separately committed counters through the user and family locks. Returning 401 before the replay transaction commits would undo the revocation. In [test_family_replay](../apps/backend/tests/test_races.py), inspect the database before retrying the winner's credentials. This distinguishes a committed family revocation from a later request accidentally triggering it. A second login for the same user must still refresh.

## Trace a role change

In `apps/backend/app/api/tenants.py`, follow scoped, modify and audit. Locking a single member row would let two owners both observe the other owner and leave simultaneously. Serializing on their shared organization row forces the second request to observe the committed change. Run `python scripts/verify.py` to exercise this with PostgreSQL as well as stale inviter authority and foreign cursors.

## Reproduce the Phase 2 review

From the repository root, use the Node version in `.node-version`, the locked frontend dependencies, Docker Compose and Chrome. Run `python scripts/verify.py`. It creates an isolated stack, runs verbose pytest against real stores, exercises Chrome and HTTPS, and removes the temporary volumes. Use `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` for the separate Windows source and history check. See the [assertions and output](PROGRESS.md#phase-2-pre-approval-audit).

- In [test_protected_actions](../apps/backend/tests/test_authorization.py), compare the observed method and path pairs with the management routes in the application's in-memory OpenAPI schema. The test supplies valid targets and versions even on denial paths. Invitation and member vectors use owner, administrator, developer, viewer order. Each PATCH row starts from the named current role. Administrator authority must cover both roles.
- In the same file, trace a project ID used under the wrong parent in both directions. Human grants span the organization's projects. Check the exact sibling record after a valid edit and archive, and reject attempts to replace either ID in the body. A viewer in the second organization can read there but cannot carry over owner rights.
- In [test_last_active_owner](../apps/backend/tests/test_races.py), an independent transaction holds the organization row. The test follows PostgreSQL lock waiters until both requests are queued. It releases the row, checks for one conflict and reads back the surviving verified, enabled owner and the single committed change. The disabled third owner must never count.
- In [the identity tests](../apps/backend/tests/test_identity.py), compare both callers' session lists with the family IDs from their signed logins. Test the Origin and CSRF headers independently. Move only the test challenge's expiry in PostgreSQL, then try an expired, fresh and used link. Removing the invited member before replay tests whether a consumed link can restore access.
- In [the outage check](../scripts/outages.py), follow the valid reset link across Redis shutdown and restart. A 503 must leave it usable after recovery. Retry the old access and refresh credentials while Redis is still stopped to check server-side revocation even after a browser cookie disappears.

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

Follow a request from [key creation](../apps/backend/app/api/keys.py) to [authorization and generation](../apps/backend/app/api/inference.py). Only the creation response carries the secret. The shared visibility query filters the organization, project grants, provider, model and optional key restrictions. Try an empty model list, then clear the restriction with null. In both cases the project grant remains the upper bound.

Read [catalog configuration](../apps/backend/app/api/catalog.py) alongside [the security helpers](../apps/backend/app/auth/security.py). The provider test opens a configuration-bound envelope locally. Move ciphertext to a different UUID in a fixture and expect authentication to fail. The simulator needs no actual credential.

The [simulator](../apps/backend/app/providers/simulator.py) returns deterministic words and synthetic counts. [The JSON codecs](../apps/backend/app/providers/adapters.py) have no transport. The four fixture suites exercise request mapping and response normalization separately from the simulated end-to-end path. No live vendor support is claimed.

Run `python scripts/verify.py` with the prerequisites in the README. The [Python](../apps/backend/tests/sdk_check.py) and [JavaScript](../apps/frontend/tests/sdk.mjs) clients share the proxy container's network namespace. Both use its localhost certificate, a scoped key on stdin and zero retries. The two clients each make three JSON and three streaming requests. An extra Python wire check completes and a deliberate socket close cancels one more stream. PostgreSQL must show 13 successes, one cancellation and zero started rows. Conflicting caps, invalid caps and unsupported options must leave the count unchanged. Trace the expired JWT and subsequent project key revocation in [outages.py](../scripts/outages.py).

To trace a request, start with [the decision record](../apps/backend/app/decisions.py) and left join provider_attempts on request_id. Count attempt IDs to preserve zero-dispatch requests. Check final_status separately from HTTP status because a committed stream can still fail. Use [the routing tests](../apps/backend/tests/test_routing.py) to reproduce a saturated gateway, a failed cold candidate and a successful fallback.

## 4 · Async transport

Follow [admission](../apps/backend/app/api/inference.py) into [Dispatch](../apps/backend/app/gateway.py). A process owns one HTTPX client with an in-memory transport. There is no upstream network pool to benchmark. Both response modes compete for eight process slots and four slots per configuration. A synchronous check and increment on the same event loop reserve capacity. Busy requests fail immediately with 503 and a one-second Retry-After before the attempt insert. No database transaction stays open while generating.

A JSON deadline defaults to 60 seconds. A stream has 30 seconds to a first usable delta or valid terminal event. Each can be overridden per model. The absolute 600-second deadline starts at ingress. The [frame decoder](../apps/backend/app/providers/frames.py) handles fragmented UTF-8 and ignores heartbeats. Only meaningful progress refreshes the 30-second idle window. The simulator emits one synthetic token per text frame. Finishing requires matching counts and a complete sentinel. The public wire uses Chat Completions chunks.

[RequestContext](../apps/backend/app/main.py) passes ASGI messages through directly. A watcher cancels the dispatch task on disconnect. Response closure, guarded persistence and capacity release run even when no first token arrived. Default Caddy handling for event-stream responses is exercised by closing a Python SDK stream after its first chunk. A fully buffered response would produce an extra success and fail the PostgreSQL check. In [test_transport.py](../apps/backend/tests/test_transport.py), compare the stalled, fragmented, continuously progressing and disconnected cases. For a 401, correlate only the server-generated request ID and the fixed log reason.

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
