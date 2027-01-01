# Verification strategy

Phase 6 runs the production Lua arithmetic against isolated Redis. A test-only wrapper freezes time for concurrent starts, fractional and backward refill, impossible costs, replay, debt, generation change and lost receipts. The API tests use the real clock and enforce authorization, denial headers, hard caps, soft warnings and scope consistency. See [the accounting tests](../apps/backend/tests/test_metering.py).

Two project keys race while the first dispatch stalls. Repeat against sibling projects with a shared parent. Inspect held and spent during and after dispatch. The crash cases inject failure after planning, dispatch intent and durable posting. Race two bounded scans, repeat them, deliver a late report twice and reconcile through the original price and UTC period. Replaying an acknowledged Redis update before SQL marks it delivered must leave a single credit. The [two-provider rehearsal](../apps/backend/tests/test_demo.py) and [operator CLI checks](../scripts/verify.py) use disposable accounts only.

Phase 5 fixes extend [test_routing.py](../apps/backend/tests/test_routing.py). Warm one model, make its unsampled peer return 503 and assert the order across two requests. Compare selection reasons, upstream status and failure codes with real dispatches. Check that 404, validation and capacity rejection persist one logical row with no attempts. Verify the final result of a malformed stream after HTTP 200.

Phase 5 adds [routing tests](../apps/backend/tests/test_routing.py). Exercise all five orderings with deterministic weights, a later tier and latency ties. Publish and invoke revisions under full and restricted keys. Inspect persisted attempt order, effective JSON and first-token bounds, outcomes and the exact revision ID. Force failures before and after the first delta. A single-slot test checks capacity at each dispatch, during backoff and on exit. Two separate interpreters compete for a Redis probe after the open interval. A stale lease cannot close a newer circuit.

The isolated verifier upgrades to 0004, seeds JSON and cancelled SSE history and compares both rows after 0005. During a Redis outage, both official SDKs enable two retries against a real local 503. Each transport must count one POST and see `x-should-retry: false`. The normal SDK path keeps retries disabled for connection loss.

Phase 4 adds [stream transport tests](../apps/backend/tests/test_transport.py) to the same verification command. Use short injected clocks for stalls and total expiry, plus a real stream lasting over 60 seconds. Check pre-header 502 and 504, interrupted 200 responses without a final marker, first-token overrides, missing finish or sentinel, split UTF-8, oversized and corrupted input, and cleanup before and after the first delta. Assert no attempt row for a capacity rejection. Check that the next JSON call succeeds after cancellation. No caller can enable test scenarios.

[Python](../apps/backend/tests/sdk_check.py) and [JavaScript](../apps/frontend/tests/sdk.mjs) exercise JSON and SSE through local HTTPS. Compare true, false and omitted usage options, both cap fields, the default, stable metadata and finish reasons. The wire check requires exactly one terminal marker. A deliberate socket disconnect must produce one cancelled attempt and no started attempts in [the database check](../scripts/outages.py). Verify 401 reason codes with signed synthetic fixtures. Search captured logs for secrets and require an exact field allowlist.

Phase 3 extends `scripts/verify.py` with [gateway integration tests](../apps/backend/tests/test_gateway.py), [offline provider fixtures](../apps/backend/tests/test_adapters.py) and both locked SDKs over local HTTPS. The management role matrix checks the expanded route inventory. Exercise both allow and deny paths. Compare the stored key digest independently, inspect safe projections and logs, test credential tampering and check cross-project database constraints.

The existing Chrome and outage checks still use disposable accounts. With Redis stopped, an expired access JWT fails and PostgreSQL refresh rotates the cookie. Generation returns 503, then revoking the project key returns 204. The revoked key must return 401 before and after recovery. No clock override or external endpoint is exposed. See [progress](PROGRESS.md) for executed evidence. Later transport and billing checks below remain planned.

## Test layers

Phase 1 audit checks use synthetic host, version, connection and error markers in the backend and dashboard tests. Verify that the public response body contains only status, the rendered page omits diagnostic values, and the ingress does not identify the serving stack. A trailing slash must never redirect to an absolute URL. The audit and verification scripts compare Node pins, inspect Compose profiles, detect local image references and check the database-only access route. Full-history and tracked-file Gitleaks checks run on every push and pull request.

Phase 1 adds GitHub Actions on pushes and pull requests for backend and frontend lint, types, Pytest, Vitest and clean builds. Add each phase's automated checks as it lands. Distinguish local reproductions from hosted CI runs. Verify the target is the private GitHub repository before pushing. Require a successful hosted run for the reviewed commit SHA, inspect required jobs for skips or failures and capture the run URL. Check that no deployment or public release step runs.

| Layer | Harness | Key assertions |
| --- | --- | --- |
| Domain | Pytest with deterministic clock, random source and HTTPX fixtures | Option validation, context limits, price revision selection, decimal rounding, normalized errors, retry eligibility and remaining time |
| Provider contracts | Recorded synthetic JSON, SSE and native streaming fixtures for each adapter | Map roles, stop reasons, token counts, missing usage, invalid credentials, throttling, content blocks, split UTF-8, truncated frames and disconnects |
| Persistence | Alembic, disposable PostgreSQL and concurrent independent SQLAlchemy sessions | Empty and populated upgrades, constraints, rollback, lock ordering, concurrent updates, stable cursor ordering and recovery |
| Shared admission | Real Redis, two app workers and concurrent clients | Atomic buckets and probe leases, state transitions, TTL, script reload, readiness failure and no process-local bypass |
| HTTP integration | FastAPI, HTTPX, actual socket server for transport tests | Auth, isolation, full completion, interruption, proxy buffering, capacity returned and request IDs on errors |
| Client compatibility | Pinned official OpenAI Python and JavaScript SDKs against local /v1 with simulated providers | Parse model lists, JSON and SSE, count client POSTs separately from upstream attempts |
| UI | Vitest and React Testing Library with controlled service responses | Forms, auth redirects, loading and empty states, role restrictions, query errors, key reveal once, provider write-only fields and comparison cancellation |
| Browser | Playwright with local Compose and demo mode | Registration, tenant switch, end-to-end controls, mobile and desktop layouts, light and dark, tab order, dialog focus, escape, live status and failure recovery |
| Operations | Prometheus scrape, Grafana provisioning and captured OpenTelemetry spans | Request correlation, actual series and panel queries, redaction, exporter failure isolation and cardinality bounds |
| Performance | Locust with separate fixed and delayed simulated providers | Throughput, failures, queue delay, gateway overhead, resource saturation, throttling and recovery under controlled faults |

## Critical scenarios

### Identity and isolation

Use Alice as owner of A and viewer of B, Bob as owner of B only and another developer of A. Give A two projects with unrelated keys. Exercise every membership action including conflicting last-owner removals and stale invitations. Test generic recovery responses, expired and reused challenges, concurrent refresh rotation, logout, CSRF, password changes and immediate session invalidation.

Substitute B identifiers in A paths, bodies, cursors and filters, then repeat with different projects inside A. Assert no foreign metadata, totals or mutations. Verify API keys cannot access management, an A key cannot resolve a B-only route or dispatch a B model, and exact model restrictions hold during fallback. Check database constraints independently. Verify no protected data survives organization switch in the browser.

Disconnect Redis behind the real ingress. General readiness must fail while `/health/ready/access` stays healthy. Advance past the ten-minute access lifetime with a valid refresh cookie. Confirm the old JWT fails, refresh rotates the cookie and issues a new JWT, and the administrator can then list sessions and revoke a leaked gateway key. Confirm the key remains unusable after recovery. Also exercise logout, session, membership and invitation revocation through ingress. Assert no Redis dependency on these paths.

Repeat with bad Origin, missing CSRF, absent, expired or revoked cookies, a disabled account and a user whose admin role was removed. Race two exchanges and replay the consumed cookie. At most one rotation can succeed and replay must invalidate the whole family, including the successor. Verify PostgreSQL throttling, unchanged absolute expiry, committed revocation and audit records. Login, password recovery and inference must return 503 during Redis loss. With PostgreSQL down, assert no token issuance and no false revocation success.

For `GET /api/v1/me/sessions`, create multiple families for two users in one organization. Check pagination, stable IDs across rotations, the current flag and exact response allowlist. Reject foreign cursors and unauthenticated access. Ensure revoked and expired families disappear. Delete another session belonging to the caller using its listed ID. Its JWT and refresh cookie must stop working. Foreign IDs return 404 even for an owner. Verify current-session deletion also clears its cookie.

### SDK and transport contract

- Run both official SDKs through the proxy with a local project key. In Phase 3 test both token cap names separately, omission, conflicting fields, invalid values, unsupported options and normalized caps. Check model discovery and JSON parsing.
- In Phase 4 consume SSE with usage requested, false and omitted. Verify null usage on earlier requested chunks, one empty-choices summary only when requested, and the final marker on the wire. Reject stream options on JSON. Check interrupted streams without a summary and verify accounting independently in Phase 6.
- In Phase 5 keep SDK defaults for a local 429 and terminal 502, 503 and 504. Verify `x-should-retry: false` through the proxy, exactly one client POST and bounded provider attempts. Repeat with client retries disabled and a socket drop or local timeout before headers. Assert no replay. A manually repeated POST is new work.
- With a controlled monotonic clock, hang a JSON provider after partial bytes. Assert the 60-second default expires with time left for fallback. Check 30-second first-token expiry independently. Apply model overrides of 120000 ms for JSON and 90000 ms for first token. Exercise pinned and routed calls, a different fallback model, route inheritance, null reset and rejection of invalid or unauthorized overrides. Assert a pinned timeout never changes model. With only five seconds left, either attempt must stop within five seconds. Verify effective timeout metadata, pre-commit 504 on exhaustion and resource cleanup.
- Stream meaningful tokens for over 60 seconds within the total limit. Test a first-token stall followed by eligible fallback, heartbeat-only traffic, idle expiry after commitment and continuous progress until total expiry. Verify backoff and queue time consume the same total, active leases survive recovery scans and no attempt begins after total expiry.

### Reliability and metering

- Parameterize all five routing strategies. Use deterministic weighted samples, zero history, ties, incompatible stream support, exhausted budget, disabled credentials and stale health. An explicit exact model cannot switch. Distinguish 401, 403 and invalid options from temporary 429, 5xx and timeouts. Test total deadline including backoff.
- Breaker tests cover CLOSED success and reset, threshold minus one, OPEN at threshold, immediate short circuit, recovery delay, one HALF_OPEN lease across workers, lease expiry, successful close, failed reopen and stale result suppression. One tenant's invalid credential must have no effect on another.
- Test stream failure before first event, after initial headers and after a text delta. Assert one logical ID, ordered attempts, no second dispatch after commit, terminal error on writable streams and no success sentinel on interruption. Disconnect a slow consumer and check task, socket, pool and reservation cleanup.
- In test mode only, load a harness-only Lua wrapper into disposable Redis. It passes an injected timestamp to the same arithmetic used by the production Redis TIME wrapper. Freeze both workers at the same instant. With capacity 10 and 50 simultaneous calls, expect exactly 10 admissions. Advance one second at 60 units per minute to admit one more. Test fractional refill, backward time, impossible cost, no partial debit and Retry-After. Run separate real-time checks for TTL, server time, outages and rejection of override inputs. A simulated timestamp cannot advance Redis key expiry.
- Precharge 100 tokens, report 35 and return 65 to each matching bucket before capacity clamping. Replay and reorder revisions across workers. Cover unsent work, uncertain usage followed by a late report, capacity after refill, overage debt, stale bucket generations, expired receipts, Redis failure before and after script acknowledgment and pending work after restart. Verify logical RPM remains consumed and each fallback has a separate token receipt.
- Run the [budget race](DATABASE_DESIGN.md) at both scopes, shared parent across different projects, equal-to-cap, soft exceedance, version rollover and UTC month change. Crash after reserve, after dispatch intent and after settlement commit before acknowledgment. Race a late result against recovery. Check no double release, no negative balances, no free retry after uncertain spend and one applied adjustment per external event.
- Run the recovery loop and one-shot command against overdue and active leases. Race two scans and reverse report order. For a USD 0.007 estimate followed by USD 0.004 reported, expect a single USD −0.003 correction affecting both original periods and unchanged held balances. Check upward corrections, warning transitions, month rollover, zero-delta source upgrade, stale estimates and conflicting IDs. Verify job lag is visible.
- Exercise the [adjustment CLI](DATABASE_DESIGN.md) with dry run, apply, duplicate event, stale revision, unauthorized operator and mismatched tenant. Check the signed ledger, request detail, balances, token settlement target and audit actor. Verify rollback on audit failure.
- Send synthetic secrets and message markers through success, failure and validation paths. Search responses, proxy output, application logs, database metadata, telemetry and frontend bundles for forbidden fields. Exclude the intended client-visible content and one-time key reveal. Check unauthorized destinations cannot receive traffic.

## Phase 6 portfolio release

Before tagging `v0.1.0-demo`, reproduce the CLI or SDK walkthrough from a clean checkout using simulated providers. Show key provisioning, routing, a pre-commit 503, successful fallback, separate attempts, limits, hard-cap denial, signed usage totals and token refund. Verify through API responses and integration assertions. Keep the full browser, chart and telemetry rehearsal below for later phases. Record the tested commit, commands and hosted CI evidence and local rehearsal results.

## Local acceptance rehearsal

The following is a proposed fixture. It exercises real authentication, stores, policy, accounting, telemetry and UI with only vendor behavior simulated. Use a clean demo organization and clearly mark every synthetic series and screen.

| Step | Action | Required evidence |
| --- | --- | --- |
| 1 | Register, verify via local inbox, sign in and create organization | Owner membership and audit record |
| 2 | Create project and reveal scoped key once | Redacted list, successful discovery and no retrievable secret |
| 3 | Enable demo-primary and demo-secondary and allow both models | Both pass connectivity checks and advertise compatible text streaming |
| 4 | Publish route/support with priority tiers and no same-candidate retry | Stored revision and validation of capabilities |
| 5 | Set key RPM and hard organization and project budgets | Visible caps, sufficient remaining capacity and warning threshold |
| 6 | Send the [example chat](API_SPECIFICATION.md) | Correlation ID and one logical request |
| 7 | Verify credential enforcement with a separate unauthorized control | Valid caller scoped to project, invalid caller causes no upstream work |
| 8 | Observe admission | One logical RPM debit and per-attempt holds before dispatch |
| 9 | Check selected candidate | Primary chosen with policy revision and reason |
| 10 | Trigger a pre-content simulated 503 with definitive zero usage | Failed first attempt, fallback reason and released first hold |
| 11 | Have secondary produce a successful response | Correct model and finish reason. Repeat separately with SSE. |
| 12 | Check recorded usage | Synthetic rates USD 1 and USD 2 per million, 12 input and 2 output tokens yield USD 0.000016 once per successful call. No open holds. |
| 13 | Inspect overview and request detail | One success and two attempts per run, fallback and usage reflected without double counting |
| 14 | Inspect metrics and dashboard | Scrape deltas and actual Grafana panels show provider failure, fallback, duration and completion |
| 15 | Read audit trail | Configuration actor, target and change with no sensitive values |
| 16 | Run automated regressions | Save test summaries, redacted failure artifacts and restore instructions. Repeat with denial, outage and post-commit failure. |

## Operational validation

Trace incoming request, authentication, quota, budget, routing, each upstream attempt and settlement. Verify JSON log correlation with the server ID. Grafana panels should cover throughput, active requests, latency histograms, errors, provider failures, fallback attempts, rate and budget rejections, and circuit counts by state. Allow labels only from bounded sets such as operation, provider kind, state, outcome and demo flag. Keep model and tenant detail in authorized SQL views.

Benchmark a direct simulator baseline and an identical gateway workload, then inject latency, 429, 503, Redis outage and slow consumers. Measure per-request time inside the gateway and upstream separately. Avoid subtracting unrelated percentiles. Report hardware, versions, worker counts, warm-up, duration, concurrency, mix, CPU, memory, connection pools, p50/p95/p99, throughput, denial accuracy and recovery time. Publish raw results and limitations. Never extrapolate simulator results to vendor latency.

Rehearse graceful shutdown with an active stream and restore an encrypted backup to isolated infrastructure. Confirm migration head, counts, ledger balances and key recovery, then invalidate stale access. Record observed recovery time and data loss. Service objectives remain unset until measurement.
