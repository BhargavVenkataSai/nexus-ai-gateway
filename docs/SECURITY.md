# Security design and threat model

Phase 6 accepts simulator grant IDs and bounded numeric controls. Controls never carry dispatch timestamps, recovery leases, refund quantities, prices from a chat body or credentials. Redis keys contain scoped UUIDs and policy generations. The request detail excludes prompts, replies, evidence text and raw secrets. An explicitly authorized database operator supplies an org-scoped evidence reference to the adjustment CLI. The ordinary runtime identity cannot grant itself that role. Only the isolated verifier provisions a temporary test operator. The worker mounts the backend runtime image and receives store access without application signing or provider encryption keys.

Phase 5 restricts policy publication to project managers and validates each grant within its organization and project. The gateway applies project and key filters when resolving an alias and checks revocation and enabled state before every send. Route bodies accept only simulator grant IDs, selection settings and bounded timers. Redis health keys contain organization, provider configuration and model UUIDs. Redis admission failures return 503. A client can see a public model ID, attempt count and fallback flag. It receives no upstream error body, circuit lease, envelope or key digest.

Phase 4 extends identity and tenancy with scoped project authentication and simulator-only inference. No full security assessment has been performed. Treat clients, browser input, provider output and forwarded headers as untrusted.

## Transport and authentication diagnostics

The only transport is a shared, in-memory HTTPX MockTransport with redirects and environment proxy discovery disabled. The gateway never passes gateway credentials, URLs, request headers or user control over failure injection to the simulator. Validate internal UTF-8 frames and project only the allowed content and finish fields. Cap each frame at 16 KiB, total content at 64 KiB and each dispatch at the selected model's output cap. Capacity is per process. These bounds do not provide distributed rate or cost controls.

Every HTTP 401 request log carries a server-selected `reason`. Signed access tokens can produce `expired` or `not_yet_valid`. Database checks can identify an expired key or family, or `revoked_session`. Other rejections use `invalid`. The public response remains generic. Never log tokens, token fragments, claims, digests, user IDs, raw URLs, headers, request bodies or exception text. Correlate by the server request ID. See [test_safe_401_reasons](../apps/backend/tests/test_transport.py).

## Key isolation

- `scripts/init_env.py` generates separate 32-byte secrets for JWTs, identity digests, project key digests and provider encryption. Startup rejects duplicates and invalid lengths. Back up the ignored values with the corresponding development database. Replacing the digest key invalidates existing project keys. Replacing the encryption key without rewrapping makes stored envelopes unreadable.
- A new project secret includes a display prefix and 32 random bytes. Only creation returns the bearer secret, with Cache-Control no-store. The application stores an HMAC-SHA256 digest under `GATEWAY_KEY_SECRET`. A lost key requires replacement. Inference checks active membership of the model in both the project grants and any key restrictions, scope, expiry, revocation and parent status. Project keys have no management authority.
- Use synthetic credentials only. AES-256-GCM under `PROVIDER_ENCRYPTION_KEY` uses a fresh 12-byte nonce and authenticates the envelope version, organization and configuration UUIDs. A modified or transplanted envelope fails closed. API projections expose `has_credential`. Audits contain changed field names only. Provider deletion disables the record and clears its envelope.
- The database and API restrict configuration to `simulator`. The only dispatch target is an in-process function. No caller can supply a vendor host, URL or transport. The four offline codecs process fixture data only. SDK tests use local Caddy TLS with a disposable key on stdin. Attempt records contain IDs, timing, caps, outcome and token counts, with no input or generated text.

For local use, Caddy overwrites X-Nexus-Client-IP with its immediate peer. Keep the backend port private. Redis counts 60 attempts per address and 10 per subject per action in 60-second windows. Link redemption uses a digest of the challenge or the verified recipient. PostgreSQL separately counts 120 refresh attempts per address and 20 per recognized family per minute. Requests without a valid cookie still consume address capacity. Failed logins use an Argon2id comparison even for unknown accounts.

The development mailbox is accessible from Docker and disappears on backend restart. Use synthetic addresses. Keep link fragments and cookies out of logs, screenshots and tickets. The console removes the fragment before rendering and requires an explicit action to redeem it. The local single-process adapter does not offer durable delivery, retries, external SMTP or automated retention of event history.

Each Redis rate check has a two-second deadline without automatic retries. Database connection attempts have a three-second timeout. On a storage error a valid logout request clears the browser cookie and reports 503. The caller can retry revocation through the session list after recovery.

## Authorization matrix

Default deny. Authorize the action on the server, load the resource in the verified organization and project, and check mutable status at use time. Organization roles initially cover every project in that organization. Project keys have narrower permissions. Project-specific human roles would require additional grants.

| Action | Owner | Administrator | Developer | Viewer |
| --- | --- | --- | --- | --- |
| Read organization, projects, enabled models, usage, health and sanitized request logs | Yes | Yes | Yes | Yes |
| Run playground | Yes | Yes | Yes | No |
| View safe key metadata and create, edit or revoke keys | Yes | Yes | No | No |
| Manage projects, providers, prices, limits, budgets and routes | Yes | Yes | No | No |
| View audit trail and member directory | Yes | Yes | No | No |
| Invite or manage developers and viewers | Yes | Yes | No | No |
| Grant, remove or change owners and administrators | Yes | No | No | No |
| Change organization identity or transfer ownership | Yes | No | No | No |

No role can read back a stored provider credential. Administrators cannot promote themselves. Lock the organization and re-evaluate both actor and target on membership changes and invitation redemption. Require at least one active owner after every transaction. Recheck inviter authority at redemption. Use generic 404 for hidden resources. Include negative tests for nested IDs, exports, search, counts, caches, stream access and direct API calls.

## Authentication lifecycle

- Verify email before issuing usable sessions. The local inbox delivers single-use links. The browser removes the verification, invitation or reset fragment from history and sends the token only in a POST body. Use a fixed trusted origin and no third-party scripts on redemption pages.
- Anyone can submit an address they do not own. To prevent an unsolicited registration from setting the mailbox owner's credentials, verification requires the matching registration password. Ignore unexpected links. If another person registered the address first, register with your own password and use the resulting link.
- Throttle verification by trusted address and token digest before Argon2id. Check the submitted password against that challenge's `pending_hash`, using a dummy comparison when no active hash exists. A mismatch leaves all pending registrations intact. Under the user and token locks, recheck the account, purpose, expiry, unused state and matched hash. Commit the chosen name and hash and invalidate competing challenges together.
- Hash passwords with Argon2id via a maintained library with generated salts. Start at least at 19 MiB, two iterations and parallelism one, benchmark and increase within operational bounds. Run hashing outside the event loop with bounded workers. Limit sign-in, registration, verification, invitation and reset by trusted client address and opaque account identifier. Return generic failures and use comparable work for unknown accounts. See [OWASP password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) and [recovery guidance](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html).
- Propose ten-minute JWT access tokens held in memory with sub, sid, session version, iss, aud, iat, exp and jti. Enforce one configured algorithm, trusted key selection, signature, purpose, issuer, audience and time validation. Read current session revocation and membership for protected actions. No authoritative roles from stale token claims. See [JWT best practices](https://www.rfc-editor.org/rfc/rfc8725.html).
- Use an opaque random refresh value in a host-only `__Host-nexus-refresh` cookie with Secure, HttpOnly, SameSite=Strict and Path=/. Proposed absolute lifetime 14 days. Persist only digests and family lineage. Lock the family on exchange and consume the predecessor and insert its successor atomically. Reuse revokes the family in a committed transaction. Coordinate browser tabs to avoid accidental concurrent refresh. Logout revokes the session, resets invalidate all sessions and remove the cookie. A lost rotation response can require sign-in again. See [RFC 9700 section 4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14).
- Require exact trusted Origin and a non-simple custom header such as X-Nexus-CSRF on browser authentication mutations, including login, refresh and logout. Reject missing origins and simple form posts. No cookie authentication on other endpoints. Prefer same origin including local TLS. Disable CORS by default, with exact development origins only if required. Never combine credentials with wildcard origins. See [OWASP CSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).

### Redis outage boundary

Route refresh, logout, personal session discovery and explicit revocations through the PostgreSQL-only access readiness path. Keep ingress limits and exact Origin and CSRF checks on refresh and logout. Login, registration, verification, password recovery, invitation issuance and generation stay blocked while Redis is unavailable.

Refresh uses PostgreSQL for rate limits in both normal and degraded operation. Atomically count attempts per trusted address and recognized family in bounded windows. Commit throttling independently of unsuccessful authentication. Do not require an unexpired access JWT. Lock the user and session family in a consistent order, verify account status, session version, fixed expiry, revocation and digest lineage, then consume and rotate in one transaction. Commit replay revocation before returning 401. Issue credentials only after successful commit. Never extend the 14-day family lifetime. Preserve browser coordination and the ordinary CSRF requirements throughout an outage.

For `GET /api/v1/me/sessions` and deletion, scope every query and cursor to the verified user. An organization role cannot grant access to another user's families. Expose only the stable family ID, timestamps and current-session flag. IDs do not establish authentication. See [OWASP session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html#simultaneous-session-logons).

For session, key, membership and invitation revocation, validate the current bearer, scope and relevant role from PostgreSQL and commit the change with its audit record. A refreshed JWT cannot restore removed privileges. A database failure returns 503. Clearing a local cookie alone cannot confirm server revocation.

## Secrets and trust boundaries

| Threat | Preventive control | Detection or recovery |
| --- | --- | --- |
| Stolen gateway key | Generate 256 random secret bits, public prefix and versioned keyed digest with a dedicated server secret. Constant-time verification. Scope to project, operations and optional models. No-store response once. | Audit issue and revoke, show last use, rotate by overlapping short-lived keys, reject archived projects and expired keys. |
| Database disclosure | Encrypt recoverable provider credentials with an established authenticated encryption library, random nonce, key version and organization/configuration binding. Keep keys outside PostgreSQL. | Rewrap under a rotated key, test restore with authorized key access, invalidate compromised provider credentials. |
| Cross-tenant exposure or SQL injection | Bound SQL, mandatory tenant repositories, composite foreign keys, fresh membership checks and cache partitioning. No unchecked mass assignment. | Two-tenant tests include a user with different roles in both. Investigate denied actions using safe metadata. |
| SSRF or credential forwarding | Fixed HTTPS vendor endpoints, TLS verification, redirects and implicit HTTP proxy settings disabled. Operator-only approved Ollama destination on isolated network. No caller URLs, arbitrary headers or untrusted discovery destinations. | Restrict egress at network layer, block metadata and unauthorized private ranges, test redirects and destination mismatch. See [OWASP SSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html). |
| XSS or scriptable model output | Render text as text. No raw HTML or automatic tool execution. Restrict CSP, frame ancestors and referrers, set nosniff and HSTS on deployed HTTPS. | Browser tests render hostile text inertly and verify sensitive responses are never cached. |
| Prompt or credential leakage | Allowlist fields across HTTP errors, traces, SQL logs, metrics, proxy logs and audits. Disable body, header, URL query and exception-local capture. Disable completion caching. | Inject synthetic canaries into secrets and messages and assert absence across sinks, including failures. |
| Excessive cost or resource starvation | Admission before dispatch, input caps, bounded output bytes, per-provider and worker concurrency, queue deadlines, pool limits, retry budget and both spend caps. | Track active requests, rejection reason, open holds and recovery lag. Stop new metered work on dependency failure. |
| Untrusted configuration or supply chain | Validate production secrets at startup. Separate runtime, migration and monitoring privileges. Pin tested dependencies and images, scan dependencies, repository secrets and builds. | Block releases on unresolved critical findings. Restrict credentials available to CI and untrusted pull requests. |

Use separate secrets for access signing, key verification, database connections and provider encryption. Local .env files stay ignored. The future .env.example contains names and safe placeholders only. Production secrets come from deployment injection or a managed store. An app process authorized to decrypt remains a sensitive trust boundary.

Before Phase 1 pushes, verify the GitHub owner, repository and private visibility, then inspect outgoing history for secrets. Limit workflow token permissions to those required by each check, following [GitHub token guidance](https://docs.github.com/en/actions/tutorials/authenticate-with-github_token). Keep CI free of deployment credentials, publishing permissions and live provider keys. Private source control and CI do not authorize deployment or public releases.

## Audit and incident handling

For an unexpected request failure the API emits an ERROR event containing only `event=unexpected_error`, the server-generated `request_id` and `exception_class`. Correlate it with the response's `X-Request-ID`. Keep exception messages, tracebacks, request paths, parameters, headers and bodies out of the event. The HTTP 500 body remains `{"status":"error"}`. Expected validation and storage failures retain their existing responses.

Write membership, project, key, provider, price, routing, limit and budget changes with actor, scope, timestamp, correlation ID, action and safe changed-field names in the same transaction. Restrict updates and deletion of audit records to retention administration. Alert on repeated failed authentication, abnormal revocations, depleted budgets and recovery backlog. On suspected exposure, disable affected configurations, revoke sessions and keys, preserve redacted evidence, rotate upstream secrets and verify access before re-enabling.

Restrict the [usage adjustment CLI](DATABASE_DESIGN.md) to authenticated operations personnel with a separate scoped grant. A dashboard role alone cannot adjust financial history. Bind the operator to a trusted runtime identity, enforce org ownership and compare the expected ledger revision. Use opaque evidence references. Audit corrections in the posting transaction. The scheduled worker can settle and retry outstanding work but cannot grant itself manual adjustment privileges.

Production and demo images must exclude the test-only Lua clock wrapper. Reject timestamps supplied to the limiter through HTTP or configuration. Never accept an untrusted attempt ID or refund amount from a client. Derive token settlements from the server ledger and match the original bucket generation.

Residual risks include malicious authorized operators, response content sent to approved external vendors, in-flight work after revocation, temporary Redis state loss on failover and uncertain vendor billing. Disable destinations lacking data-processing approval. No regulatory compliance, penetration testing or production readiness is implied.
