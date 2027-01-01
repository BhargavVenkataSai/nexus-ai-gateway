# Decision record

Phases 0 through 3 are approved. Phase 4 is under review. Later decisions remain design guidance until their validation gates pass. See [progress](PROGRESS.md) for executed checks.

## Review priorities

| Decision | Proposed default | What a different choice changes |
| --- | --- | --- |
| Local baseline | Python 3.12, Node 26 LTS preferred with conditional Node 24 fallback, npm, Compose for data stores and local HTTPS for the browser | Other runtime versions require a separate compatibility run. Local certificate trust may require a manual environment step. |
| Permissions | Owner and administrator manage keys. Developers use the playground. All human roles are organization-wide. | Project-specific membership or developer key issuance changes grants and isolation tests. |
| Fallback consent | Exact names stay pinned. Only project routes can cross providers. | Transparent substitution would require explicit disclosure and a separate compatibility policy. |
| Financial boundary | USD, UTC calendar months, organization and project holds per attempt, conservative treatment of uncertainty | Different currencies, time zones or invoice-based enforcement require different ledger semantics. |
| Data handling | Metadata only, no completion cache, limited retention as [proposed](DATABASE_DESIGN.md) | Content logging requires a separate privacy, encryption, access and deletion design. |
| Demo | Two explicitly labeled simulated configurations, local test inbox and no paid traffic | Live provider verification and real mail delivery require separate authorized credentials and destination review. |

## ADR 01 · One deployable application

Use the requested directory structure under the existing workspace, with one FastAPI app, a React SPA and supporting containers. Keep lifecycle tasks such as recovery as commands in the same Python package. Splitting authentication, routing and billing into services would introduce distributed joins and new failure modes. A monolith shares a failure domain. Revisit separate worker pools or deployments after measuring inference load against management latency.

## ADR 02 · Runtime and integration checks

Prefer Node 26 LTS. The [release schedule](https://nodejs.org/ro/blog/announcements/evolving-the-nodejs-release-schedule) forecast October 2026 and the [release table](https://nodejs.org/en/about/previous-releases) now lists 26 as LTS and the installed 23 as end-of-life. In Phase 1 check [Vite requirements](https://vite.dev/guide/), template, native and peer dependencies and run clean builds and tests. Fall back to Node 24 LTS only for a documented incompatibility. Pin the verified version consistently for developers, Docker and CI.

Phase 1 selected Node 26.15.1 LTS and Python 3.12.16 in containers. The Windows environment already had Python 3.12.10, Node 23 and a running PostgreSQL 18 service. Use a project-local Node installation for compatibility. Keep PostgreSQL 18.7 and Redis 7.4.12 in isolated Compose services. Their base images and Caddy 2.11.9 are pinned by digest. No host database connection is needed.

Use uv 0.14.0 with uv.lock and npm ci with package-lock.json. Pin direct packages to stable releases and review transitive versions before updates. TypeScript 5.9.3 satisfies the typescript-eslint 8.77.0 peer range. The optional React Hooks lint plugin pulled in a prerelease Babel dependency, so Phase 1 uses ESLint with TypeScript rules. Reconsider that plugin when its dependency tree meets the stability requirement. Update pins deliberately with a clean build and full verification.

Use one async SQLAlchemy session per task and pool HTTPX clients over application lifespan with credentials supplied per request. Close streaming responses explicitly even during cancellation. Synchronous handlers could simplify a small demo but tie up workers during long generations. Async code still requires bounded queues and offloading CPU-heavy hashing. See [SQLAlchemy concurrency](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html#using-asyncsession-with-concurrent-tasks) and [HTTPX streaming](https://www.python-httpx.org/async/#streaming-responses).

## ADR 03 · Separate persistence from admission

PostgreSQL owns durable configuration, usage and funds. Use [row locks in consistent order](https://www.postgresql.org/docs/current/explicit-locking.html) for concurrent reservations. The organization budget can become a hot row. Measure lock wait before introducing sharding. Redis handles ephemeral quotas, retry allowances and health, with [short atomic scripts](https://redis.io/docs/latest/develop/programmability/eval-intro/) and [same-slot keys](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/) for each atomic group. Do not place monetary truth in volatile counters. An interrupted request can consume quota without consuming spend. Redis restart can reset burst capacity. Require explicit readiness and conservative warm-up after state loss.

## ADR 04 · Adapter contract and interoperability

Use a typed internal transport contract with list_models, validate_credentials, health_check, generate_completion, stream_completion and normalize_error. Convert upstream frames to bounded internal events for content, finish, usage and failure. HTTP status alone cannot identify every provider failure. Reject unknown mappings safely. Use HTTPX in production adapters. Official OpenAI clients are test dependencies for the public API.

| Adapter | Starting point to verify again before integration | Contract risk |
| --- | --- | --- |
| OpenAI | [Chat completions](https://developers.openai.com/api/reference/resources/chat) | Model-specific output limits and supported options vary. Map output cap explicitly. |
| Google Gemini | [OpenAI compatibility endpoint](https://ai.google.dev/gemini-api/docs/openai) | Compatibility surface and version may change. Pin endpoint and test system instructions, safety finishes and usage. |
| Groq | [OpenAI compatibility notes](https://console.groq.com/docs/openai) | Shared request shape does not guarantee parameter support. Enforce a capability allowlist. |
| Ollama | [Native chat API](https://docs.ollama.com/api/chat) | Parse native streaming JSON, map prompt and evaluation counts and restrict operator-defined local destinations. |
| Simulated | Deterministic, separately labeled demo configurations | Exercise failures, latency, cancellation and usage through the normal gateway. Never present as verified vendor support. |

Keep capability metadata explicit and fail closed on unsupported combinations. Catalog discovery alone cannot prove price or semantic equivalence. Store price revisions with provenance. No scraped or permanent vendor price constants.

## ADR 05 · Browser sessions and identity

Prefer in-memory bearer access plus rotated opaque refresh cookies over long-lived browser storage. The cost is CSRF protection and coordination between tabs. Use a first-party verification and reset workflow with a local inbox for development. Consider a managed identity provider for future enterprise SSO. See the [security controls](SECURITY.md).

## ADR 06 · Operations and scale

Start with one application process per container, separate Prometheus scrape targets per replica and bounded metric dimensions. Never label metrics with arbitrary models, paths or identifiers. See [Prometheus label guidance](https://prometheus.io/docs/practices/naming/). Stream traces to a configurable OpenTelemetry receiver when enabled. A separate persistent trace backend is optional. Keep the dashboard useful when telemetry export is down. Scale targets, region, email delivery vendor, production secret manager, retention approvals, RPO and RTO remain open before external deployment.

## ADR 07 · Late usage and manual corrections

In Phase 6, use an immutable base event plus signed deltas. A unique event key suppresses duplicate delivery. A stronger source can supersede an estimate even when reservations are closed. Reprice against the original revision and adjust both original periods atomically. Never release holds twice. [Posting rules](DATABASE_DESIGN.md) cover stale evidence, concurrent reports and zero-cost source changes.

## ADR 08 · Stream timing

Phase 4 enforces separate JSON attempt, first-token, idle-gap and maximum-total timers. The streaming defaults remain 30 seconds to first token, 30 seconds without progress and 600 seconds total. Heartbeats cannot keep stalled work alive. Apply the model-specific timing rules in ADR 18. Phase 5 permits pre-commit fallback within the remaining total only. Budget leases must outlive this limit and cleanup.

## ADR 09 · SDK compatibility

Accept both output cap names individually and normalize before dispatch. Phase 3 checks JSON and Phase 4 checks SSE using pinned official Python and JavaScript SDKs against local simulators. Follow [Chat Completions usage framing](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) for `stream_options.include_usage`. Reject unsupported options explicitly. Internal accounting is independent of client usage display.

## ADR 10 · One retry owner

Use `x-should-retry: false` on all terminal chat HTTP errors, including exhausted attempts and rate denials. Verify this behavior in Phase 5 against [Python client handling](https://github.com/openai/openai-python/blob/main/src/openai/_base_client.py) and [JavaScript client handling](https://github.com/openai/openai-node/blob/master/src/client.ts). These implementation details can change. Disable client retries for network failures because a lost response carries no header. See the [Python SDK retry settings](https://github.com/openai/openai-python#retries). Full client-key replay storage is deferred to avoid retaining private output. Explicit resubmission can still incur another charge.

## ADR 11 · Deterministic limiter tests

Share the bucket arithmetic between production and a test-only Lua wrapper. Production uses [Redis TIME](https://redis.io/docs/latest/commands/time/). Only a disposable test instance accepts an injected timestamp. This applies from Phase 2 authentication throttling through Phase 6 quota testing. Test key expiry separately with a real clock.

## ADR 12 · Refresh and revocation during outages

Provide independent PostgreSQL access readiness in Phase 1. In Phase 2, refresh, logout, personal session listing and session, invitation and membership revocation work without Redis. Add Phase 3 key revocation on this path. Without refresh, a ten-minute JWT expiry could prevent an administrator responding to a leak. Allow an existing valid refresh cookie to rotate under PostgreSQL locks with the same CSRF, Origin, replay detection and fixed family expiry rules. Use PostgreSQL refresh throttling in all modes. Login and generation remain blocked during Redis loss.

## ADR 13 · Token quota settlement

Phase 6 reserves input plus capped output per attempt, then returns unused tokens to the original buckets. Reconcile absolute totals against a versioned Redis receipt and retry from a durable SQL target. This costs extra metadata but prevents duplicate refunds. Keep RPM charged. Expired receipts cannot safely credit a new bucket. Monetary corrections remain independent.

## ADR 14 · Scheduled recovery and operator tools

Phase 1 specifies a separate Compose process using the backend image. Phase 6 runs a scan every minute or an equivalent one-shot scheduled invocation. Avoid scheduling inside every API worker. Provide the restricted `python -m app.usage.adjust` CLI with dry-run, revision, reason, evidence and audit checks. Keep manual corrections off the public API.

## ADR 15 · Continuous checks

From Phase 1, allow creation or connection of a private GitHub repository and pushes of reviewed project commits. Confirm owner and privacy before pushing. Run lint, types, tests and builds using GitHub Actions [push and pull request triggers](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows). Require passing hosted jobs for the reviewed commit SHA and record the run URL. Keep manual review evidence alongside CI. Phase 11 extends verification. This scope excludes deployment and public releases.

For the Phase 2 verification fix, the existing repository is now public. The approved workflow is to push the scanned changes to `audit/phase-2` and merge into `main` after CI passes. This change does not deploy the application or create a release.

## ADR 16 · Demonstrable interim release

After the Phase 6 gate, tag the verified local commit `v0.1.0-demo` with an API walkthrough and measured test evidence. Demonstrate simulated fallback, limits, budget denial and corrected accounting before dashboard work. Do not publish a release, claim vendor verification or imply production readiness.

## ADR 17 · Personal session discovery

Add `GET /api/v1/me/sessions` in Phase 2. Expose the authenticated user's active families by stable ID, safe timestamps and current-session flag. The same ID targets DELETE and survives cookie rotation. A family record supplies a single lock for rotation and revocation. Scope every result and cursor by user, independent of organization roles.

## ADR 18 · Model-specific attempt timeouts

A hung JSON provider needs a shorter bound than the overall request so fallback can still run. Start with 60 seconds for a complete non-streaming response and 30 seconds for a stream's first token. Owners and administrators can override `json_attempt_timeout_ms` and `first_token_timeout_ms` per model for slower inference. For each candidate, use the model setting first, then the route setting if applicable, then the server default. Pinned calls use the model setting directly or inherit the server default. Clip all waits to the remaining total. A timeout preserves the caller's model and fallback restrictions.

## ADR 19 · Local identity and delivery

Use Argon2id with two concurrent off-thread operations, 32 MiB, three passes and one lane. Sign access JWTs with HS256 using one independent random 256-bit secret. A second secret keys purpose-specific credential and throttle digests and scopes pagination signatures. Changing these values invalidates outstanding credentials. Production key rotation is outside the local setup.

Use the ephemeral local mailbox instead of an external mail service. Verification and password recovery last 30 minutes. Invitations last 48 hours. Store credential digests in PostgreSQL and protect the delivered links like passwords. Refresh and logout remain on the database-only path in ADR 12. Use fixed minute counters for identity. The general inference token bucket remains Phase 6 work.

## ADR 20 · Tenant concurrency and verification

Serialize writes on the organization row. Recheck membership, invitation authority and ownership inside that transaction and append audit events before commit. Use scoped keyset pagination and require version preconditions on settings edits. Keep the Phase 2 UI focused on accounts, sessions and initial project setup. Test the remaining administration endpoints directly. Exercise installed Chrome against the disposable HTTPS stack on both the laptop and the private runner workflow.

## ADR 21 · Bind verification to one registration

An email link establishes mailbox access. A different person could have supplied the registration password. Require both the token and the password that matches its own pending hash. This extra entry prevents a mailbox owner from accidentally activating credentials chosen by someone else, whether the unsolicited registration arrived first or last.

Keep one pending hash and name per challenge. Apply the existing Redis limits before checking the password. Release the read connection during Argon2id work, then lock the user and challenge and recheck eligibility and the exact matched hash. A mismatch returns the same error as an invalid link and leaves the challenge unused. Success installs only the matching registration and clears competing challenges in one transaction. The existing schema supports this change.

## ADR 22 · Correlate unexpected errors without request contents

Record the exception class and server-generated request ID in a structured error event. The ID connects a generic 500 response to its server log. Omitting exception text and tracebacks limits diagnostic detail but avoids recording credentials, request data or driver parameters. Exercise this boundary with synthetic message, URL, header and body markers.

## ADR 23 · Simulator-only JSON dispatch

The only executable provider is the local simulator. Keep the OpenAI, Gemini, Groq and Ollama JSON mappings as offline fixture codecs. Do not accept URLs or build a provider client. The Python and JavaScript SDKs are locked test dependencies. Both run over the disposable proxy's loopback HTTPS connection with retries disabled. This tests client interoperability without vendor traffic. Vendor authentication, live behavior, pricing and streaming remain unverified.

## ADR 24 · Separate project authentication from credential recovery

Verify a random project bearer by its HMAC-SHA256 digest. Encrypt a synthetic provider credential with AES-GCM and bind it to the configuration and organization. Use independent keys for these purposes. Leave new models disabled until an administrator enables them and grants them to a project. A restricted key can only narrow project access. Keep one metadata row per pinned request and return 504 on a terminal timeout.

## ADR 25 · Bound simulator transport and delay stream commitment

Reuse one HTTPX client per process with an in-memory simulator transport and no live network path. Reserve capacity without queueing before recording a dispatch. Start with eight shared slots and four per configuration. These are development defaults pending load testing. Apply model-specific JSON or first-token timeouts and clip them to the same 600-second ingress deadline. Only meaningful deltas renew the 30-second idle timer.

Use direct ASGI sends and a disconnect watcher. Wait for text or a verified terminal event before sending headers. After commitment the gateway can only signal a stream error or close. Always close the source, release the slot and bound the separate final database update. A hard process loss or unavailable database can still prevent persistence. Durable recovery belongs to a later phase.

## ADR 26 · Keep authentication diagnostics private

To investigate intermittent 401s, attach a fixed reason code to the correlated request log. Classify verified JWT time failures and stored session expiry or revocation separately. Use a generic invalid code for other failures. Do not log claim values or include diagnostic details in the response.

## ADR 27 · Preserve request identity across attempts

Pin the policy revision once. Persist the request and its first dispatch together and give each additional dispatch its own UUID and ordinal. Recheck grants, credentials, context, capacity and health on every send. Exact names stay pinned. A transient failure can advance a route before commitment. The first downstream headers close that option even if a write subsequently fails. Always leave the capacity context before sleeping or advancing.

## ADR 28 · Lease one simulator probe across workers

Use Redis TIME and one atomic Lua transition per admission or result. Five eligible failures open a circuit for 30 seconds. The first eligible worker acquires an exclusive probe through the remaining total deadline plus five seconds. Rotate the generation at opening, probe acquisition and completion. Ignore stale reports. Keep retry admission under a shared 30-per-minute window per provider configuration, with one same-candidate retry and a maximum of three dispatches per request. Use full jitter up to 200 ms for that one repeat. These are development settings. A process crash may leave a started attempt until recovery is implemented.

## ADR 29 · Explain admission and sample new candidates

Record the logical result separately from each observed upstream response. Use a closed set of server-generated reasons, grant IDs and numeric HTTP codes. Keep raw errors, tokens and request content out of the history. The final write is bounded and independent of dispatch. A crash or store outage can still leave incomplete evidence.

For latency routing, retain tier precedence and promote unsampled candidates. A failure timestamp shared through Redis puts that candidate last within its tier for 30 seconds or until success. This permits another sample later without counting a failure as a fast success. A permanent provider rejection affects ordering without advancing the transient breaker counter.

## ADR 30 · Reserve the full simulator bound at both scopes

Pin the synthetic price and UTC month on each attempt. For admission, count UTF-8 prompt bytes plus four framing units per message and the normalized output cap. Round the reservation up to twelve decimal places. Acquire the parent and child in that order. Commit both reservations before simulator I/O. A project denial rolls back the parent update. This serializes hot organizations but keeps a single enforceable spending ceiling.

## ADR 31 · Use Redis receipts for quotas and PostgreSQL for spend

Redis server time drives refill. One Lua evaluation tests all applicable scopes before changing any balance. Charge parent RPM on the first attempt and upstream RPM on every attempt. Settle tokens by absolute revision. A lost response can be retried without accumulating credits. Losing the original receipt requires review. Redis never authorizes a spend correction.

## ADR 32 · Reconcile in the original period

Record dispatch intent before sending. Treat expired planned work as unused and expired dispatched work as potentially chargeable up to its reservation. Keep measured totals, estimates and manual adjustments distinguishable. The gateway, scanner and CLI all lock the parent and attempt before entering the same posting function. Preserve the source event and apply signed changes in its original month. Backlog review uses an authenticated SQL operator and scoped grants. A scan or report cannot overwrite a manual revision.
