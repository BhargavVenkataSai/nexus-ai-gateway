# Interview preparation

## Phase 6 walkthrough

A project has USD 0.010 left and two generations each need USD 0.007. Trace the winning parent and child locks, the refused sibling and a final charge of USD 0.004. Then interrupt dispatch before a receipt arrives. Explain why an expired planned hold closes at zero while a dispatched one first posts an estimate. A later absolute report becomes a signed delta in the original month. Redis receives an absolute target and monotonic revision. A repeated acknowledgment changes neither ledger nor bucket. Show how an expired receipt requires review without delaying a financial correction.

## Phase 5 walkthrough

**Why try an unmeasured model first?** Sorting unknown latency last can starve a new model of samples. A failure leaves latency unknown, so a separate Redis timestamp moves that candidate behind healthy peers for 30 seconds. This keeps failure latency out of the successful moving average.

**Why record a request with no attempts?** A capacity rejection explains a user-visible error without implying provider traffic. A skipped grant gets an internal reason and no dispatch ordinal.

Explain how two failed attempts and a successful fallback yield one request and three ordered rows. Show the policy reference, the per-attempt slot count during backoff and the first content boundary. Then race two workers after cooldown, expire the winning lease and deliver an old success. The generation check keeps the newer probe authoritative. Explain why the SDK needs a retry hint on an HTTP error and an explicit zero-retry setting for a lost response.

## Phase 4 walkthrough

**Why wait to send HTTP 200?** In [Dispatch](../apps/backend/app/gateway.py), an early timeout can still return 504 and an invalid first frame can return 502. Once a text delta is visible, status is fixed. Send a safe error frame if possible and close without a success marker. A heartbeat never commits the response.

**Why three stream clocks?** A first-token deadline bounds startup. The idle deadline detects stalls even with heartbeats. The total deadline covers the whole request, including a stream that makes progress forever. The [transport tests](../apps/backend/tests/test_transport.py) also check that the JSON timer cannot cut off a healthy minute-long stream.

**How do you prove cancellation?** A client exception alone proves little. Close a real stream, then check the database for a cancelled attempt and zero started rows. In controlled tests also watch the generator close, test both sides of commitment, saturate the provider and issue a successful follow-up. An abrupt process loss still needs durable recovery.

**Why can a client omit usage?** The gateway always validates the simulator's final token counts. The display option only controls the public summary. The official SDKs parse the events and a separate wire check asserts exactly one final marker.

**How do you diagnose a 401 without credentials?** Correlate the response request ID with the safe reason in the [request log](../apps/backend/app/main.py). A signed token can be outside its time window or reference a revoked session. Avoid logging the token or its decoded claims.

## Phase 3 walkthrough

**Why store the two secrets differently?** In `apps/backend/app/auth/security.py`, gateway authentication recomputes a keyed digest from the presented bearer. Recovering that bearer is unnecessary. Provider settings use authenticated encryption because a credential must be recoverable. Moving an envelope to another organization or configuration invalidates its authentication tag. Phase 3 exercises this with synthetic values only.

**Why can a model disappear from a working key?** The current provider, catalog activation and project grants must still permit it. A key can narrow that set. Both endpoints in `apps/backend/app/api/inference.py` use the same query. A valid key without the required scope receives 403. A model outside the allowed set returns 404.

**How do you prove the SDK sent the expected cap?** Compare the normalized output cap, finish reason, usage and returned words. Check one legacy cap, one current cap and an omitted cap. Confirm that submitting both together returns 422 without creating an attempt. `scripts/outages.py` checks the final count after both clients finish.

**What does a passing fixture establish?** The code can map that synthetic request and parse that response. It cannot establish vendor availability, actual tokenization or protocol drift. Only the simulator can execute. A slow pinned fixture in `apps/backend/tests/test_gateway.py` must time out once, record the effective limit and return 504.

## Phase 2 walkthrough

**Why check PostgreSQL when a JWT is signed?** The signature authenticates claims at issuance. `apps/backend/app/auth/security.py` checks current session and account state, and `app/api/tenants.py` checks current membership. This adds database work but enforces revocation on the next request.

**What if two tabs refresh together?** The browser uses Web Locks. Concurrent submissions outside the browser still reach a serialized exchange. One can win, and replay then invalidates the entire family. A lost response may require a fresh sign-in. See `apps/backend/app/api/accounts.py`.

**What survives a Redis outage?** Follow `scripts/outages.py` from a signed expired fixture to a rotated cookie and revocation requests through Caddy. PostgreSQL still enforces refresh counters and stores session, membership and invitation state. Login, recovery requests and reset submissions return 503. The same reset link works after recovery. A PostgreSQL outage prevents successful refresh and logout confirmation.

**How would you catch a missing role check?** Exercise each protected HTTP operation with valid inputs as all four roles, an outsider and an anonymous caller. An administrator may change a developer to a viewer. Changing a developer to an owner or demoting an owner must both fail. Check the stored role and version after denial. See the [matrix and results](PROGRESS.md#phase-2-pre-approval-audit).

**Can an owner edit every project?** Only within an organization in which they have the required role. Put the same user in another organization as a viewer and expect 403 on edits there. Pair a real project with the wrong organization and expect 404. For two projects under one parent, verify that editing one leaves the other's fields and version unchanged.

**How do you prove two owners cannot both leave?** Explain the shared organization lock and the active-owner query. Queue both requests behind that lock. Race two removals, two demotions and one of each. One request must receive 409. Read back the surviving owner and count the committed changes. A disabled owner must not make the second departure legal.

**Does a 401 prove replay protection?** A rejected predecessor alone tells us little about its successor. Check the committed reuse event and zero live refresh tokens in the family. Retry the winning JWT and cookie and expect two 401s. A second login for the same user should still work.

**What can an organization owner see about another user's sessions?** Membership grants no session access. Compare exact IDs and current flags for two users sharing an organization. A foreign cursor returns 422 and a foreign deletion returns 404. Separately, missing, wrong or repeated Origin or CSRF headers must block authentication POSTs before they can change a cookie.

**Why remove a member before retrying an invitation?** Duplicate membership could mask a broken single-use check. Once removed, the former member must still get 404 when replaying the accepted link. For verification and reset, test expiry separately from reuse and confirm a fresh link succeeds between those failures.

## Phase 0 walkthrough

Separate the working foundation from the planned gateway. For Phase 1, explain why general readiness should return 503 during a Redis outage while liveness and database-only readiness remain 200. Point to scripts/verify.py for the reproducible outage rehearsal. Use the [architecture](ARCHITECTURE.md) to draw the request path, the [schema](DATABASE_DESIGN.md) to explain transaction boundaries and the [test strategy](TESTING_STRATEGY.md) to define evidence.

**Why start with one application?** Admission involves identity, policy and funds. Keeping them within one codebase makes changes easier to test and lets the ledger use local transactions. The first scaling question is whether inference saturation harms management latency. Measure that before introducing a service boundary.

**What happens if the upstream provider finishes but the gateway loses its response?** The attempt may be billable. Keep an unresolved hold, record uncertainty and reconcile later. Deduplicated database writes protect local balances. They cannot guarantee that an external provider executed only once. Explain how a late report corrects the original period and how the CLI rejects a stale manual revision.

**When can the gateway switch providers?** Only for an explicitly permitted route, compatible candidate and eligible failure while time, quota and funds remain. A client that has received stream headers gets a terminal failure if that stream breaks. Replacing the remainder would join unrelated generations.

**Why disable automatic client retries?** The gateway may already have retried or switched providers. A final response header can stop supported SDKs from replaying that HTTP error. A client timeout may occur before any headers arrive. Disable automatic client retries and explain the remaining risk of deliberate resubmission.

## Questions for later phases

Use these as design prompts. Add actual evidence, source locations and encountered defects as each phase lands.

| Phase | Interview question | Points to explain | Demonstration to prepare |
| --- | --- | --- | --- |
| 1 | How can CI verify the code being reviewed? | Private remote, push trigger and required hosted jobs | Compare the reviewed commit SHA with the passing Actions run. |
| 2 | How can an administrator revoke a key after the JWT expires during a Redis outage? | Independent access readiness, PostgreSQL rotation, CSRF, replay detection and fresh permissions | Refresh after ten minutes, list personal sessions, revoke the key and verify login stays blocked. |
| 3 | Why handle the two kinds of keys differently? | One-time reveal, digest verification, reversible encryption and key rotation | Show redacted metadata and revocation without displaying a real secret. |
| 4 | Why use separate JSON and first-token timers? | Complete response versus initial progress, per-model overrides, pinned requests and total time | Compare a stalled JSON attempt with a slow model that has an override. |
| 5 | How do replicas avoid a recovery stampede? | Shared state, leased HALF_OPEN probe, generation checks and retry limits | Race workers after recovery timeout. |
| 6 | How can late evidence correct a settled attempt? | Signed ledger deltas, original periods, token refund revisions and stale evidence | Run recovery, deliver a real result twice and verify both balances. |
| 7 | Why might one completion inflate request counts? | One-to-many joins, aggregate grain and scoped query keys | Compare one request with two attempts to the chart. |
| 8 | What makes a streamed comparison tricky? | Partial frames, independent abort signals, terminal markers and separate costs | Cancel one side while the second finishes. |
| 9 | Why avoid a request ID metric label? | Unbounded cardinality, sensitive metadata and correlation through traces | Follow one failed attempt from dashboard to sanitized detail. |
| 10 | What does a mock benchmark establish? | Controlled latency, load mix, saturation, percentiles and limits of inference | Explain the methodology before showing measurements. |
| 11 | How do you know a backup is usable? | Restore isolation, migration version, credential recovery and revocation safety | Report a rehearsed recovery with observed time and data loss. |

In a portfolio walkthrough, clearly distinguish simulated provider behavior, tested application behavior and any unverified live integration. Replace forecasts with measurements only after running the relevant checks.
