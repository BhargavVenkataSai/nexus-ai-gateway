# Progress and evidence

## Phase 6 - Shared limits and simulator accounting

**Pending review on `phase-6`.** Phase 5 fixes passed [final hosted checks](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/53253065079) before the approved fast-forward to `d2a80c1` on main. All responses, prices and reports in this section use the local simulator. No paid dispatches.

### Rebase onto approved Phase 5

[Main CI](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/53254505703) passed after the merge. In `apps/backend`, `alembic heads` printed exactly `0006_metering (head)` and `alembic history` confirmed `0005_decisions -> 0006_metering`. The populated upgrade preserved three requests, including one rejection without a dispatch, and both original attempts. No prior request acquired retroactive spend.

[The quota and budget regression](../apps/backend/tests/test_metering.py) verified rejected status, a skipped grant, an empty attempt list, zero pending holds and zero cost for 403 budget_exceeded, 422 quota_capacity and 429 rate_limited. The [fallback test](../apps/backend/tests/test_demo.py) retained the upstream 503 then 200, the first failure category, fallback selection and final completion reason. Total simulator cost remained USD 0.000016. The original latency and zero-attempt regressions passed as well.

### Evidence for reviewers

| Test | Observed behavior |
| --- | --- |
| [test_atomic_admission and test_token_receipt](../apps/backend/tests/test_metering.py) | Two rules admitted 10 of 50 simultaneous calls. The shared token balance retained 50 units. One more call fit at 1000 ms. A 100 token precharge corrected to 35 returned 65 once, a newer 120-token report created debt of 20, and a stale revision had no effect. Refill clamped the refund at capacity. Lost receipts and replaced generations received zero extra credit. |
| [test_caps_and_limits](../apps/backend/tests/test_metering.py) | The hard cap returned 403 and the parent held zero. A soft cap allowed an excess and warned. An oversized debit returned 422, the next valid call succeeded and its repeat returned 429 with wait headers and client retries suppressed. The scoped detail showed three unused tokens credited and revision 1 applied. |
| [test_concurrent_holds](../apps/backend/tests/test_metering.py) | One request held USD 0.007 under a USD 0.010 cap. The second received 403. The first settled at USD 0.004 with USD 0 held. Both scenarios passed, one shared project and two sibling projects drawing on a common parent. |
| [test_crash_recovery](../apps/backend/tests/test_metering.py) | Simulated failures after reservation, dispatch intent and PostgreSQL posting. Two simultaneous worker scans plus a replay posted one base per attempt. Unsent cost was zero. Unknown dispatch reserved seven output tokens and posted an estimate. A reported dispatch retained four output tokens. When a Redis acknowledgment was lost, recovery acknowledged revision 1 without another refund. |
| [Late usage](../apps/backend/app/usage/ledger.py) | Repriced the model and advanced the accounting month before delivering duplicate usage. The signed adjustment left USD 0.000016 in both original December 2023 periods with zero current spend. The recovered attempt retained its cancellation outcome. A conflicting report set the review flag and a stale manual revision returned 409. |
| [Two-provider API rehearsal](../apps/backend/tests/test_demo.py) | The synthetic 503 preceded content. The fallback succeeded. SQL showed one request, two attempts and USD 0.000016 for 12 input and two output units. The API exposed zero remaining holds and refund evidence. The RPM rejection and hard budget denial produced 429 then 403, with two simulator sends overall. |
| [Operator proof](../scripts/verify.py) | The runtime login and a reviewer targeting another organization were denied. Preview left the revision count at one. Applying twice recorded one reviewed delta with identity, reason and evidence. A separate stale submission returned 409. |

### Verification

Run `python scripts/verify.py` on an isolated Compose project. [Migration 0006](../apps/backend/migrations/versions/0006_metering.py) and [worker](../apps/backend/app/usage/recover.py) use the same image as the API. The test stack rehearses downgrade, populated upgrade, readiness, two concurrent scans and explicit replay. The host subset excludes integration tests. [Management authorization](../apps/backend/tests/test_authorization.py) covers all 46 protected actions for six caller classes.

In the isolated local stack the backend reported **93 passed in 115.80s** and the frontend reported **8 passed**. Host pytest passed 47 with 46 integration cases deselected. Formatting, lint, strict typing and script checks passed. Both official SDKs verified JSON, SSE and usage options over localhost. The browser rehearsal passed registration, verification, sign-in, tenant and project selection, reload, sign-out, reset and revocation. The isolated runtime printed `Recovery scan completed: 0 expired holds resolved` after the race fixtures had closed their holds. The simulator rehearsals used test-only exceptions at durable boundaries, lease expiry and fresh scans. They did not kill a host machine.

The [shared verifier](../scripts/verify.py) ended with `Phase 6 verification passed`. A populated migration rehearsal preserved both historical attempts. The stack registered a healthy recovery worker. Both SDKs counted one POST each on 503 despite two retries being enabled. After the local HTTPS disconnect test SQL recorded 13 successful attempts, one cancelled and zero started for the scoped SDK key. Integration output included `Redis outage passed` and `PostgreSQL outage passed`. The verifier disposed of its own containers, networks and volumes. The [Phase 6 workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aphase-6) lists the exact hosted revision and results.

Two startup checks failed while the worker ran its scans. The readiness check now reads the heartbeat directly and allows startup grace. An early database integration pass uncovered PostgreSQL parameter inference on a repeated integer precharge used for both int and bigint columns. Explicit casts fixed the ambiguity. The passing API and restart tests exercise both types.

The Phase 6 acceptance gate remains open. The demo tag is reserved for the reviewed commit.

## Phase 5 fixes · Approved and merged

Phase 5 fixes were approved and merged at `d2a80c1`.

The [decision migration](../apps/backend/migrations/versions/0005_decisions.py) follows 0005_routing. [Request finalization](../apps/backend/app/decisions.py) records the end result independently from [attempts](../apps/backend/app/gateway.py). [Admission](../apps/backend/app/api/inference.py) records skipped grant IDs with safe reasons. A valid key can produce a rejected request with zero attempts. Invalid credentials have no trusted tenant and produce only a safe HTTP log. Historical rows use legacy markers. Missing upstream codes stay null. A crash or database failure may leave incomplete diagnostics.

### Routing checks

| [Test](../apps/backend/tests/test_routing.py) | Assertions and observed results |
| --- | --- |
| test_zero_attempts | **PASS**. An unknown route, invalid cap and full capacity returned 404, 422 and 503. Each produced one rejected request and no attempts. Both saturated grants were recorded with reason `capacity`. |
| test_route_attempts | **PASS**. A transient error, retry and successful fallback recorded `priority, retry, fallback` with statuses `503, 503, 200`. The final outcome was success. A terminal 403 recorded credentials as the failure category. |
| test_stream_boundary | **PASS**. Malformed content after commitment kept HTTP 200 but recorded a failed request and a protocol failure. There was no second attempt or success marker. |
| test_latency_exploration | **PASS**. Output was `Latency exploration ['compact', 'text', 'text']`. The unsampled candidate failed with 503, the measured peer succeeded and the next request preferred that peer. A 30-second Redis penalty allows later exploration without treating failures as latency samples. |

### Verification of the fixes

- Local `python scripts/verify.py` reported `83 passed in 104.01s`. The populated migration check preserved a successful JSON attempt and a cancelled stream, including their original identities and final states.
- The host backend subset passed 46 tests with 37 integration cases deselected. Ruff formatting and lint, mypy on 45 files, script checks and the host frontend lint, eight tests, type check and build passed.
- `git diff --check origin/main HEAD` and `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` passed. The tracked source and history scans found no leaks.
- [Implementation CI](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/53252630650) passed on [3337af1](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/3337af1e103466aa7439dde3c36dd0d3e0d58691) with `83 passed in 89.14s`, eight frontend tests, locked builds, browser, SDK, migration and Redis and PostgreSQL outage checks. The [branch workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aphase-5-fixes) records the final documentation revision.

## Phase 5 - Simulator routing and recovery probes

**Approved and merged.** [Phase 4 CI](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52957462378) passed before the fast-forward to `539df48` on main. The first Phase 5 commit is [the migration](../apps/backend/migrations/versions/0005_routing.py). The [simulator implementation](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/5f34c8f052063827df5ce571ea37b53411a28cf5) adds project policies and per-attempt admission. All model traffic used the local simulator.

### Evidence for review

| Check | Observed result |
| --- | --- |
| [Migration rehearsal](../scripts/verify.py) | Downgraded the isolated stack to base and upgraded to 0004. Captured the full rows of a successful JSON attempt and a cancelled SSE attempt. Both matched after upgrade with only the new request ID and ordinal removed for comparison. Both parent IDs, timestamps and modes matched. |
| [Selection and policy tests](../apps/backend/tests/test_routing.py) | Priority, cost, latency, availability and weighted tests passed. Invoked all five through chat, checked the compact cost winner and restricted key visibility, and published successive revisions. |
| [Retry and fallback](../apps/backend/tests/test_routing.py) | A 503 dispatched text, text, compact. The success reported three attempts and fallback. Exhaustion returned 502. A provider 403 ended after one call. A pinned failure dispatched once. Rows shared a policy ID and contiguous ordinals. With one slot, each send held one slot and backoff and exit held zero. |
| [Timers and stream commitment](../apps/backend/tests/test_routing.py) | JSON used 15 then 1200 ms and SSE used 20 then 1300 ms. Both recorded timeout then success. A 100 ms total budget ended in 504 with one attempt. Invalid input after a role frame allowed fallback. After the first text delta the same error produced one interrupted stream, one attempt and no final marker. |
| [Shared breaker](../apps/backend/app/breaker.py) | Five failures opened the circuit. Two independent Python processes raced for admission after the test advanced the Redis gate. Exactly one acquired the probe on each race. Failure reopened it and success closed it. Stale success after lease replacement had no effect. The latency sample moved from 80 to 70 ms after a 40 ms observation. |
| [SDK retry check](../scripts/outages.py) | Redis outage returned 503 over local HTTPS. With two retries enabled, both official clients observed the suppression header and each counted exactly one POST. Normal SDK runs recorded 13 successes, one cancelled stream and zero active attempts. |

### Verification

- [Hosted CI on 5f34c8f](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52969873236/job/164002916535) passed with `81 passed in 87.40s`. The migration comparison and both single-POST SDK counters passed there as well. The [phase-5 workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aphase-5) identifies subsequent evidence-only commits.
- Local `python scripts/verify.py` ended with `Phase 5 verification passed`. Pytest reported `81 passed in 99.35s`. Eight frontend tests, lint, typing, locked builds, Chrome, local TLS, the long stream, disconnect recovery, both SDKs and separate Redis and PostgreSQL outage rehearsals passed.
- The host backend subset passed 46 tests with 35 integration tests deselected. Ruff formatting, lint, mypy, script checks, whitespace validation and `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` passed. Both tracked-file and history scans reported zero findings. Host frontend lint, eight tests and the typed production build also passed.
- Earlier runs caught missing authorization matrix entries, a timeout fixture that tripped the five-failure breaker, an ambiguous equal-rank timer fixture and a JavaScript lint error. The final run includes the corrected fixtures and SDK counter.
- Recovery from process loss and monetary accounting remain outside this simulator phase. A process crash or unavailable final write can leave a started row. No vendor dispatch or production load measurement was performed.

## Phase 4 · Simulator JSON and SSE

**Approved.** Phase 3 passed [branch CI](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52468904948) before a fast-forward merge to `02cacd0`. [CI on main](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52511235978) also passed.

[Admission](../apps/backend/app/api/inference.py), [transport](../apps/backend/app/gateway.py), [frame parsing](../apps/backend/app/providers/frames.py), [simulator](../apps/backend/app/providers/simulator.py) and [migration 0004](../apps/backend/migrations/versions/0004_transport.py) implement the [API contract](API_SPECIFICATION.md). [ADRs 25 and 26](DECISIONS.md) explain capacity, cancellation and 401 logging. See [engineering notes](ENGINEERING_GUIDE.md), [test strategy](TESTING_STRATEGY.md) and [interview preparation](INTERVIEW_PREPARATION.md).

### Phase 4 assertions and observations

| Test | Assertion and result |
| --- | --- |
| [Python SDK](../apps/backend/tests/sdk_check.py) and [JavaScript SDK](../apps/frontend/tests/sdk.mjs) | **PASS**. Both listed only `sdk/text`, parsed JSON and SSE, verified stable chunk IDs, model, creation time, text, finish reasons and both cap names. Each reported `models, JSON, SSE, usage true/false/omitted, six 422s`. The raw HTTPS response ended with exactly one `[DONE]`. |
| [test_stream_contract](../apps/backend/tests/test_transport.py) | **PASS**. True produced null usage on two content chunks and the finish chunk, then one empty-choices summary. False and omission produced no usage field or summary. All three persisted two output tokens, success and a 30000 ms first-token limit. |
| [test_pinned_json_attempt](../apps/backend/tests/test_gateway.py) and [test_stream_deadlines_and_protocol](../apps/backend/tests/test_transport.py) | **PASS**. A delayed JSON call returned 504 at a 10 ms override. A role and heartbeats could not satisfy a 75 ms first-token override. Output included `first 504 timeout`, `idle 200 timeout` and `total 200 timeout`. Deliberately short test-only idle and total limits interrupted stalled and progressing streams. After HTTP 200 the final event carried a correlated error without a success marker. |
| [test_long_stream](../apps/backend/tests/test_transport.py) | **PASS**. Hosted output was `13 deltas over 61273 ms`. The stream finished successfully beyond the default 60-second JSON limit and recorded 13 output tokens. |
| [test_fragmented_utf8_and_terminal_only, test_malformed_stream and test_stream_deadlines_and_protocol](../apps/backend/tests/test_transport.py) | **PASS**. Byte-split UTF-8 and a valid empty completion decoded. Fourteen malformed cases failed closed. Invalid initial data gave `pre 502 failed`. Invalid data and missing termination after text gave `post 200 failed` and `truncated 200 failed`, with no usage summary or success marker. |
| [test_capacity_limits and test_disconnect_and_capacity_recovery](../apps/backend/tests/test_transport.py) | **PASS**. Both process and provider limits denied excess work. While one slot was occupied, JSON returned 503, Retry-After 1 and no attempt row. Disconnect before text, after text and during a blocked write closed the generator and returned capacity. Cancelled counts progressed through 1, 2 and 3 with zero live rows. Each follow-up returned 200. |
| [Socket close and PostgreSQL check](../scripts/outages.py) | **PASS**. The Python client closed after the first chunk through Caddy. The isolated database reported `SDK attempts: 13 success, 1 disconnected, 0 started`. |
| [test_safe_401_reasons](../apps/backend/tests/test_transport.py) and [test_expiry_scopes_and_grant_removal](../apps/backend/tests/test_gateway.py) | **PASS**. Signed time shifts, a malformed credential, a revoked session and expired project keys returned generic 401s. The correlated log used `expired`, `not_yet_valid`, `invalid` or `revoked_session`. The test checked the exact log fields and excluded tokens, IDs from claims and caller markers. |

### Phase 4 checks and limitations

- The [first hosted run](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52513976466) reproduced a local timeout fixture failure. The old delay stub accepted only positional arguments. The in-memory HTTPX handler calls it by name, causing TypeError and 500 before the delay. Updated the stub and retained the 504 and single-dispatch assertions.
- In the backend virtual environment, `ruff format --check .`, `ruff check .`, `mypy` and `python -m pytest -q -m "not integration"` passed. The host subset ran 41 tests and deselected 31 integration tests. From the root, `ruff format --check scripts` and `ruff check scripts` passed. In `apps/frontend` with Node 26.15.1, `npm.cmd run lint`, `npm.cmd test` and `npm.cmd run build` passed with eight tests, TypeScript and a production build.
- From the root, `python scripts/verify.py` reported `72 passed in 90.99s` locally and `72 passed in 78.70s` on [hosted CI](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52514587355/job/162468480838) for [6f5ef9c](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/6f5ef9cc7778f227d7c1d305f79d856a46e40cb3). Both passed eight frontend tests, locked builds, types, Chrome, migration rollback and upgrade, both SDKs, Redis and PostgreSQL outages and ended with `Phase 4 verification passed`. The additional blocked-write and expired-key logging assertions also passed locally. The [branch workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aphase-4) records the SHA for subsequent documentation checks.
- `git diff --check origin/main HEAD` and `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` passed. Tracked files and full Git history both reported `no leaks found`.
- Development limits are eight concurrent dispatches per process and four per provider configuration. No network provider or production load was tested. Cancellation cleanup assumes a running process and writable PostgreSQL. A process crash or failed final database write can still leave an unresolved row. Durable recovery is outside Phase 4.

## Phase 3 · Project keys and simulator-only inference

**Approved and merged at `02cacd0`.** The [Phase 3 implementation](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/73a310b99fcbd3c072d00027d3ae6275fd90bf9b) passed [GitHub Actions run 52466371390](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52466371390/job/162307248636). The [branch workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aphase-3) records the full SHA and run link for each revision, including documentation updates.

The [migration](../apps/backend/migrations/versions/0003_gateway.py), [key routes](../apps/backend/app/api/keys.py), [catalog](../apps/backend/app/api/catalog.py) and [inference routes](../apps/backend/app/api/inference.py) implement the [HTTP contract](API_SPECIFICATION.md). [ADRs 23 and 24](DECISIONS.md) cover separate secrets and the simulator boundary. See the [security notes](SECURITY.md), [engineering walkthrough](ENGINEERING_GUIDE.md) and [interview examples](INTERVIEW_PREPARATION.md). Only the deterministic simulator can execute. The four vendor formats use synthetic fixtures. No paid or live calls, real vendor credentials, streaming, fallback or Phase 4 work.

### Phase 3 assertions and results

| Test | What it checks | Observed result |
| --- | --- | --- |
| [test_one_time_key_and_project_boundary](../apps/backend/tests/test_gateway.py) | Independently compute HMAC-SHA256, inspect the stored row, check responses and logs, swap projects and revoke. | **PASS**. Only the 201 response exposed the full key, with `Cache-Control: no-store`. Digest and prefix matched. List, edit and audit omitted key and digest. Sibling projects listed only `demo/text` and `demo/compact` respectively. Cross-project edits, revocation and unauthorized model calls returned 404. A mismatched database grant failed. Revoke returned 204, then list and chat returned 401. |
| [test_expiry_scopes_and_grant_removal](../apps/backend/tests/test_gateway.py) and [test_protected_actions](../apps/backend/tests/test_authorization.py) | Require active keys, the correct scope, active model grants and role permissions. | **PASS**. Expired keys returned 401 for list and chat. Wrong scopes returned 403. Removing the grant or disabling the provider produced 404. All six callers matched the expected results across 34 management actions each. |
| [test_encrypted_credentials_and_no_urls](../apps/backend/tests/test_gateway.py) | Check the AES-256-GCM envelope, organization and configuration binding, fresh encryption, tampering, secret disclosure and caller URL rejection. | **PASS**. Correct IDs decrypted the synthetic credential. Wrong IDs raised `InvalidTag`. Rewriting the same credential changed the envelope. Corruption returned 503. No plaintext in the stored row, response bodies, headers, audit or captured logs. Live kind and URL overrides returned 422. |
| [test_pinned_json_attempt](../apps/backend/tests/test_gateway.py) | Check the request ID, cap, timeout and stored attempt, including a delayed simulator. | **PASS**. The 10 ms override produced one call to `text`, 504, retry disabled and a timeout row with cap 7. No prompt or generated text in the success row. |
| [test_openai_fixture, test_gemini_fixture, test_groq_fixture, test_ollama_fixture and test_adapter_errors](../apps/backend/tests/test_adapters.py) | Compare request fields, normalize responses and classify failures offline. | **PASS**. Four provider fixture tests and four error cases passed. The codecs mapped 401, 429 and 503 to credential, throttling and availability errors. |
| Official OpenAI [Python](../apps/backend/tests/sdk_check.py) and [JavaScript](../apps/frontend/tests/sdk.mjs) clients | List only the permitted model over local HTTPS. Parse JSON content, finish reason and usage. Exercise `max_tokens`, `max_completion_tokens` and the default separately. | **PASS**. Each listed only `sdk/text` and printed `models, JSON, caps 1/2/512, four 422s`. Both fields together, zero, negative and unsupported `n` failed with retries disabled. Six successful attempts total. |
| [scripts/outages.py](../scripts/outages.py) | Expire the owner's access token, stop Redis, refresh through PostgreSQL and revoke the project key before restoring Redis. | **PASS**. The refresh cookie rotated. Output included `Redis down: chat 503, key revocation 204, revoked key 401`. The revoked key still returned 401 after restart. Both Redis and PostgreSQL outage checks passed. |

### Phase 3 checks and issues

- Run `python scripts/init_env.py` from the root to create missing local secrets. The existing values stay in place. With the backend virtual environment active in `apps/backend`, `ruff check .`, `ruff format .`, `mypy` and `python -m pytest -q -m "not integration"` passed with 35 source files checked and 25 tests passed, 26 deselected. From the root, `ruff check scripts` and `ruff format --check scripts` passed.
- In `apps/frontend` with Node 26.15.1, `npm.cmd run lint`, `npm.cmd test` and `npm.cmd run build` passed, including eight tests, TypeScript and the production build.
- From the root, `git diff --check origin/main HEAD` and `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` passed. Both the tracked file and full history scans reported `no leaks found`.
- The first integration run exposed three incorrect URLs in the test client. Resolving `/v1` from the host root fixed the duplicate management prefix. A later local run with a long wall-clock gap returned 401 instead of 404 on a removed member's organization read after login. The cause was unconfirmed. The original status assertion remains in place.
- The full local rerun of [python scripts/verify.py](../scripts/verify.py) returned 401 after logout and 404 after login as expected. It reported `51 passed in 25.67s` locally and `51 passed in 21.13s` on Ubuntu. Both runs passed eight frontend tests, locked builds, lint, types, migration rollback and upgrade, Chrome, both SDKs and both service outages. Both ended with `Phase 3 verification passed`.

## Phase 2 verification and error handling

The [verification fix](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/5d8247a6060197542b6da2709c168fb14d0815fa) requires the password chosen for the registration that produced the email link. A wrong password leaves the link available for retry. The browser prompts for that password and warns the recipient to ignore unsolicited links. See [the API contract](API_SPECIFICATION.md), [security controls](SECURITY.md) and [ADRs 21 and 22](DECISIONS.md). No schema changes or Phase 3 work.

| Regression | Assertions and observed results |
| --- | --- |
| [test_verification_binds_registration](../apps/backend/tests/test_identity.py) | Both `re-registration` and `unsolicited` returned `[422, 400, 400, 204, 400, 401, 200]`. Missing password and both mismatched pairs failed. Both hashes were still pending. The owner's original pair succeeded, the competing pair became invalid, the stranger could not sign in and the owner signed in with the chosen name. |
| [test_verification_throttle and test_authentication](../apps/backend/tests/test_identity.py) | Ten wrong passwords returned 400. A correct attempt in the same window returned 429 with a positive Retry-After. Login remained blocked. Expired, fresh and reused verification returned `[400, 204, 400]`. |
| [test_unexpected_error_log](../apps/backend/tests/test_health.py) | An injected RuntimeError produced one ERROR event with only the event name, exception class and server-generated request ID matching the response. No exception text, stack, forged ID or request markers appeared. HTTP 500 returned `{"status":"error"}`. |
| [Verification form](../apps/frontend/tests/Account.test.tsx) and [Chrome](../apps/frontend/tests/browser.mjs) | The form requires a masked password before submission. Chrome submits a wrong password, retries the same link with the registration password and signs in. |

### Verification runs

- Local `python scripts/verify.py` passed 39 backend tests and eight frontend tests, locked builds, lint, strict types, Chrome, migrations and both outage scenarios. The separate Windows frontend lint, type check, build and eight tests also passed with Node 26.15.1. The tracked source and full history scans reported no leaks.
- The [first hosted run](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52103749832) passed all 39 backend and eight frontend cases before failing during the Chrome reset stage. That stage covered several steps and the log could not identify which one failed. Login and recovery share the Email label. The browser check now waits for each destination heading before filling fields and reports the individual reset step without logging credentials. Timeouts and assertions remain in place.
- The repository was public at the time of this follow-up. The [audit branch workflow](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/workflows/foundation.yml?query=branch%3Aaudit%2Fphase-2) records the verified commit and run URL in its job summary. Merge into main requires the final branch revision to pass.

## Phase 2 pre-approval audit

**Awaiting review.** Phase 3 remains untouched. The audit expands the original 21 backend cases to 35. The new checks use disposable accounts, PostgreSQL, Redis and the local mailbox. The HTTPS outage scenario stops the isolated containers. No application permissions or schema changes were needed.

**All seven items passed.** The [hosted job and raw output](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52098797479/job/161094601436) passed for [audit commit 0fcaf7cb9fed063c88f294d7e29a06823077f5b0](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/0fcaf7cb9fed063c88f294d7e29a06823077f5b0) on `audit/phase-2`. The results below use that run. Race winners can vary. The tests assert the allowed outcomes and committed state regardless of arrival order.

- `python scripts/verify.py` reported `35 passed in 28.70s` locally and `35 passed in 14.42s` on Ubuntu. Both ran seven frontend tests. The job checked locked builds, lint, strict types, Chrome, migrations and both outages. It ended with `Phase 2 verification passed`.
- `git diff --check origin/main HEAD` produced no errors. `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` reported `no leaks found` for the 75 tracked files and seven reachable commits at the audit revision.
- The prior tests checked the permission helper and selected routes, raced two removals and tested expired resets. The audit adds complete route coverage, forced lock contention, direct checks of persisted state, a valid reset during an outage and separate expiry and reuse checks. See the [reproduction steps](ENGINEERING_GUIDE.md#reproduce-the-phase-2-review).

### Assertions and observed output

| Item | Test | Assertion | Actual result |
| --- | --- | --- | --- |
| 1. Protected actions | [test_protected_actions](../apps/backend/tests/test_authorization.py), [test_permissions](../apps/backend/tests/test_identity.py) | Match every management method and path, verify allowed and denied calls, inspect membership versions and invitation state, deny unknown roles and actions. | **PASS**. All six callers covered 20 actions each. The table below groups all 276 responses, including the target-role combinations. |
| 2. Tenant boundaries | [test_tenant_and_project_boundaries](../apps/backend/tests/test_authorization.py), [test_tenant_isolation](../apps/backend/tests/test_identity.py) | Swap project parents in both directions. Reject foreign IDs, filters and cursors. Compare sibling, foreign and audit records after editing and archiving one project. | **PASS**. Wrong-parent GET/PATCH/DELETE `[404, 404, 404, 404, 404, 404]`. Viewer writes `403`, injected fields and foreign cursor `422`, foreign membership and invitation mutations `404`. Remaining local/foreign `1 1`. |
| 3. Rotation and replay | [test_family_replay](../apps/backend/tests/test_races.py) | Queue two requests with the same cookie. Separately replay a grandparent after two rotations. Check committed revocation before retrying either credential. Leave a different family usable. | **PASS**. Race `[200, 401]`, ancestor `[200, 200, 401]`. Both reported `revoked=True, live=0, reuses=1`. Winner JWT, winner cookie and unrelated cookie returned `[401, 401, 200]`. |
| 4. Active owner | [test_last_active_owner](../apps/backend/tests/test_races.py) | Queue both departures behind the organization lock. Require one conflict, exactly one enabled, verified owner matching the rejected caller and one committed change. A disabled third owner cannot count. | **PASS**. DELETE/DELETE `[204, 409]`, PATCH/PATCH `[200, 409]`, DELETE/PATCH `[409, 200]`. Each reported `active 1 changes 1`. |
| 5. Browser and session scope | [test_auth_headers and test_personal_sessions](../apps/backend/tests/test_identity.py) | Omit, alter and duplicate each header independently on every auth POST. Compare the exact IDs, field allowlist, flags and pages of two users in one organization. Check stable rotation IDs and exclude revoked or expired families. | **PASS**. Seven routes each returned `[403, 403, 403, 403, 403, 403]`. GET /api/v1/me/sessions showed `own sessions 2 current [True, False]` twice. No bearer `401`, foreign cursor `422`, foreign DELETE `404`, own DELETE `204`. |
| 6. Redis stopped | [outages.exercise](../scripts/outages.py) | Rotate after access expiry, revoke a session, invitation and membership, log out, retry old credentials and test login and both recovery steps. Redeem the same reset link after recovery. | **PASS**. Live/access/general `(200, 200, 503)`. Expired JWT `401`, invalid headers `403/403`, rotation `200`. Three DELETEs and logout `204`. Old JWTs and cookies `401`, removed membership `404`. Login, forgot and reset `503`. Same reset after restart `204`. |
| 7. Single-use links | [test_authentication and test_invitation_expiry_and_reuse](../apps/backend/tests/test_identity.py) | Expire a real challenge, redeem a fresh one, then reuse it. Confirm the account stays unverified on expiry, the old password fails after reset and a consumed invitation cannot rejoin after removal. | **PASS**. Expired/fresh/reused verification `[400, 204, 400]`, reset `[400, 204, 400]`, invitation `[404, 201, 404]`. |

### Role matrix output

Within each group sequences preserve request order. Where all entries match, × gives the number of calls. O, A, D and V denote owner, administrator, developer and viewer. A target vector follows that order. The outsider has a valid account and no membership in the tested organization. The anonymous caller supplies no bearer.

| HTTP action | Owner | Administrator | Developer | Viewer | Outsider | Anonymous |
| --- | --- | --- | --- | --- | --- | --- |
| GET profile, sessions and organizations | 200 ×3 | 200 ×3 | 200 ×3 | 200 ×3 | 200 ×3 | 401 ×3 |
| Create organization, accept own invitation, delete own session | 201/201/204 | 201/201/204 | 201/201/204 | 201/201/204 | 201/201/204 | 401 ×3 |
| Accept another user's invitation, delete another user's session | 404 ×2 | 404 ×2 | 404 ×2 | 404 ×2 | 404 ×2 | 401 ×2 |
| GET, PATCH organization | 200/200 | 200/403 | 200/403 | 200/403 | 404 ×2 | 401 ×2 |
| GET members, invitations and audit | 200 ×3 | 200 ×3 | 403 ×3 | 403 ×3 | 404 ×3 | 401 ×3 |
| Project list, detail, create, edit, archive | 200/200/201/200/204 | 200/200/201/200/204 | 200/200/403/403/403 | 200/200/403/403/403 | 404 ×5 | 401 ×5 |
| Invite O/A/D/V | 201 ×4 | 403/403/201/201 | 403 ×4 | 403 ×4 | 404 ×4 | 401 ×4 |
| Revoke invitation O/A/D/V | 204 ×4 | 403/403/204/204 | 403 ×4 | 403 ×4 | 404 ×4 | 401 ×4 |
| Remove member O/A/D/V | 204 ×4 | 403/403/204/204 | 403 ×4 | 403 ×4 | 404 ×4 | 401 ×4 |
| PATCH each O or A to O/A/D/V | 200 ×8 | 403 ×8 | 403 ×8 | 403 ×8 | 404 ×8 | 401 ×8 |
| PATCH each D or V to O/A/D/V | 200 ×8 | 403/403/200/200 each | 403 ×8 | 403 ×8 | 404 ×8 | 401 ×8 |

Phase 2 grants human access at organization scope. Reading both sibling projects is expected. The isolation check verifies that a write selects only its addressed project. These tests make no claim about project keys or future gateway actions.

## Phase 2 · Identity and tenancy

**Phase 1 approved. Phase 2 under review.** No Phase 3 implementation, provider credentials, deployment or public release.

**Hosted verification passed.** The private [GitHub Actions run 52093567663](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/52093567663) passed for implementation commit `adce866298faf159b06ced7a7acaff0134d83b02`. The Ubuntu job ran the source and history audit, pinned Node setup, clean dependency installs, builds, lint, typing, 21 backend and seven frontend tests, Chrome, migrations and both store outages. The job ended with `Phase 2 verification passed`. The follow-up evidence commit runs the same gate automatically. Stop for review before Phase 3.

### Delivered scope

- `apps/backend/migrations/versions/0002_identity.py` follows the blank foundation. It introduces accounts, action challenges, session families and lineage, refresh counters, organizations, memberships, invitations, projects and append-only audit records.
- `apps/backend/app/auth/`, `app/api/accounts.py`, `app/api/tenants.py`, `app/db/` and `app/main.py` implement authentication, rotation, permissions, tenant scoping and version checks. Caddy forwards the management API without a Redis readiness gate.
- `apps/frontend/src/Account.tsx`, `Workspace.tsx`, `services/account.ts` and `account.css` implement the browser flows, organization switching, project setup and active sessions. The health console is at /status. Membership administration and settings edits are API operations. Further management screens belong to Phase 7.
- The Compose configuration and `scripts/init_env.py` add independent signing and digest secrets while preserving existing credentials. Identity mail goes to a local temporary mailbox accessible through Docker. See the [walkthrough](../README.md) and [decisions 19 and 20](DECISIONS.md).

### Environment and verification

Checked the existing Python environments, npm dependency tree, project-local Node, Docker images and services before adding missing packages. The development stack uses isolated Compose stores. The laptop's PostgreSQL 18 service and global runtimes were left alone.

| Check | Evidence |
| --- | --- |
| Backend locks | Project-only uv install with exact argon2-cffi 25.1.0, PyJWT 2.15.1 and email-validator 2.4.0. Docker uses `uv sync --locked`. |
| Frontend locks | Node 26.15.1, React Router 8.5.5, React Hook Form 7.94.0, Zod 4.6.7, resolvers 7.0.29 and playwright-core 1.66.1. Exact npm installs with strict engines reported zero vulnerabilities. Chrome was already installed. |
| Backend from apps/backend | `ruff format --check .`, `ruff check .`, `mypy` and `pytest -q -m "not integration"` cover formatting, lint, strict types and 16 store-independent cases. |
| Frontend from apps/frontend | `npm.cmd run lint`, `npm.cmd run build` including strict TypeScript, and `npm.cmd test` passed with seven tests. |
| Integration from repository root | `python scripts/verify.py` builds isolated images and runs all backend and frontend checks, the Chrome flow, migration rollback and upgrade, and both outage scenarios. The host shell uses the pinned Node binary on PATH. |
| Source and history | `git diff --cached --check` and `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` check tracked source, reachable Git history, Node pins, readiness paths and documentation. |

The first extended Redis outage run exposed a login timeout exceeding ten seconds. Removed automatic Redis retries and bounded each identity rate check at two seconds. The HTTPS test retains its original deadline. It uses an expired signed test JWT with a live cookie. Tests exercise session, invitation and membership revocation now. Gateway key revocation remains part of Phase 3.

The next run passed the Redis outage but exposed a bad test expectation after service recovery. A logged-out member must receive 401. The test now checks that response, signs the member back in and checks for 404 on the removed organization.

### Local results

- `python scripts/init_env.py`, `docker compose up -d --build --wait --wait-timeout 120`, `docker compose ps` and `docker compose exec -T backend alembic current` confirmed four healthy services and `0002_identity (head)` on the existing development stack. The recovery worker remains disabled.
- `python scripts/verify.py` passed all 21 backend tests and seven frontend tests. The backend suite covers real PostgreSQL and Redis, concurrent refresh replay, stable session IDs, current and foreign sessions, expired challenges, reset invalidation, role restrictions, stale invitations, final-owner races, scoped cursors and nested resources. Chrome covered registration, verification, session restore, tenant switching, project creation, sign-out, reset and revocation.
- The isolated migration downgrade made both readiness checks return 503. Upgrade restored both to 200. With Redis stopped, access stayed at 200 while general readiness returned 503. Expired access failed, refresh rotated and the owner revoked a session, invitation and membership. Login, registration, recovery and invitation creation returned 503. With PostgreSQL stopped, refresh issued no token, logout cleared the cookie and returned 503. Both stores recovered.
- The first development smoke check used Windows curl, which could not check revocation for the local CA. Python with `ssl.create_default_context(cafile=...)` checked the certificate and hostname without changing machine trust. The initial catch-all SPA route returned HTML for unknown API paths. Caddy now rewrites only known browser routes. Verified 200 for /, /register, /forgot, /status and both readiness URLs, 401 for unauthenticated /api/v1/me and /api/v1/organizations, and 404 for /v1/models.
- `ruff check scripts` and `ruff format --check scripts` passed. The audit checked 11 Markdown files, 59 local links, five JSON examples, 23 tables and 20 consecutive decisions. Gitleaks found no leaks in the 70-file tracked snapshot or reachable history. Scans do not guarantee the absence of every secret format.

## Phase 0 · Planning for review

**Phase 0 approved.** See the Phase 1 record below for implementation evidence.

### Initial inspection

The project workspace was empty, including hidden files. No Git working tree, repository instructions, code, dependency manifests, lockfiles, tests, Compose files, environment template, CI or other project configuration existed. No active virtual-environment or matching database and gateway configuration variable names appeared in the inspected shell. No secret values were read for setup.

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

## Phase 1 · Pre-approval audit

Scope is limited to the foundation. The [audit commit](https://github.com/BhargavVenkataSai/nexus-ai-gateway/commit/e96b0424201f7e5d8d23c73802c191f39d8f7f63) has [one hosted run covering all items](https://github.com/BhargavVenkataSai/nexus-ai-gateway/actions/runs/51951976229). The evidence below refers to that commit. Subsequent pushes repeat the checks with the new commit SHA in the job summary.

Run the following from the root with Git, Python, Compose and Gitleaks 8.30.1. The scanner can also be placed on PATH. CI downloads the pinned Linux build and verifies its SHA-256 checksum.

```powershell
python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe
python scripts/verify.py
```

| Item | Result | Command | Observed output or assertion |
| --- | --- | --- | --- |
| 1. Health API and dashboard | PASS | `python scripts/verify.py` | `Health responses: status only, identifying headers absent`. Pytest reported 12 passed and Vitest reported 4 passed. |
| 2. Documentation images | PASS | `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` | `Documentation: 11 Markdown files, 0 drive-local image paths`. The earlier chat screenshot was never embedded in a document. No image needed copying. |
| 3a. Node | PASS | `Get-Content .node-version`, `.\.local\node-v26.15.1-win-x64\node.exe --version` and `python scripts/verify.py` | Project `26.15.1`, local executable `v26.15.1`, Docker checks `v26.15.1`. The workflow checks NEXUS_NODE_VERSION against the pin and the actual container binary. |
| 3b. Recovery worker | PASS after fix | `docker compose config --services`, `docker compose --profile recovery config --services` and `python scripts/verify.py` | `Recovery worker: profile=recovery, scale=0, default=absent, containers=0`. Only the profile includes the definition. |
| 3c. Tracked source and history | PASS | `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` | `Tracked files: 54 scanned`, `Git history: 3 reachable commits`. Gitleaks reported `no leaks found` for both. |
| 4. Access readiness name | PASS | `python scripts/audit.py --gitleaks .local/gitleaks/gitleaks.exe` and `python scripts/verify.py` | `Access readiness: /health/ready/access in FastAPI, Caddy, UI, README and contracts`. The canonical URL returned 200. The alternative name returned 404. |

**Privacy.** Caddy previously returned a Via header and automatic trailing-slash redirects included the request host. Removed the header and disabled those redirects. Tests use synthetic host, version, connection and error markers with both readiness checks, including unexpected driver failures. The dashboard test checks the rendered DOM, including attributes, on mixed healthy, unavailable and failed responses. The TLS test checks the public page and probe headers as well as exact status bodies during recovery. Scope covers visible diagnostics and HTTP metadata. It does not promise that a downloaded frontend library cannot be fingerprinted.

**Runtime.** Windows still selects v23.11.0 by default outside the project environment. The project-local binary is separate. The frontend manifest previously allowed any 26.x patch. Both manifest and lock now require 26.15.1. The Node build stage uses a digest-pinned image. Caddy serves static files at runtime. The worker had previously been described only in documentation. The new zero-scale declaration has no credentials or network, and an explicit guard prevents accidental execution. No recovery logic or Phase 2 endpoints were added.

**Scan boundaries.** The script runs Gitleaks dir against an export of files listed by `git ls-files`, then `gitleaks git --log-opts="--all --full-history -m" --redact=100` in a full clone. A separate local comparison of the three development credentials against tracked files and reachable Git objects found no matches. No credential values are printed. Scanners can miss unknown formats, and unreachable objects or external copies are outside the claim.

**Regression checks.** Both lint and type checks, production builds, TLS, Alembic downgrade and upgrade, and PostgreSQL and Redis outage recovery passed. In live / access / general order, the HTTP results were 200/200/200 normally, 200/200/503 with Redis stopped and 200/503/503 with PostgreSQL stopped or the schema behind. Each recovery restored 200/200/200.
