# HTTP contract

Phase 6 implements simulator-only routing alongside identity, project keys, catalog management, model listing and JSON or SSE chat. [Metering](../apps/backend/app/api/metering.py) exposes scoped controls and ordered charge evidence. The management API prefix is `/api/v1`. The OpenAI-compatible prefix is `/v1`.

## Conventions

- Management uses `/api/v1` and short-lived user bearer JWTs except for public identity actions and cookie refresh/logout. Inference uses `/v1` and a gateway bearer key exclusively. Never pass secrets in URLs.
- Return a server-generated `X-Request-ID` on every response. A chat ID is the same identifier. Use UTC RFC 3339 timestamps, UUIDs for resources, integer token counts and decimal strings for USD. Missing measurements are null.
- Accept JSON only for request bodies. Reject unknown fields, invalid enums, unbounded lists and unsupported options. Proposed caps are 1 MiB per decompressed request, 64 messages, a default of 512 output tokens and a configurable server maximum further constrained by the model. Reject unsupported content encodings.
- Management lists return `{items, next_cursor}`. Default limit 25, maximum 100. Use opaque cursors bound to tenant, sort and filters. Time filters use inclusive `from` and exclusive `to` in UTC. Cap analytics ranges at 90 days initially.
- GET returns 200, POST creates with 201 unless specified, PATCH/PUT returns the updated representation, DELETE revokes or archives with 204. Use version ETags and If-Match for mutable settings. Return 428 when missing and 412 for a stale edit. Irreversible actions require confirmation in the UI.
- Apply [permissions](SECURITY.md) on each operation. Missing or invalid credentials yield 401, insufficient rights within a visible scope 403, unknown or foreign resources 404. Never expose upstream error bodies.

## Identity and organization control

All paths in this section are relative to `/api/v1`. Braces denote path parameters. The organization prefix O is `/organizations/{org_id}` and P is `O/projects/{project_id}`.

Use `Content-Type: application/json`, `X-Nexus-CSRF: 1` and the exact Origin `https://localhost:8443` (or the configured port) for auth POSTs. Send `{}` for refresh and logout. Passwords take 12–128 characters. Verification and reset both require `token` and `password` in the JSON body. Verification checks the password chosen during that registration. Reset sets a new password. Both login and refresh return the user projection (id, name, email) alongside access_token and expires_in. Use `Authorization: Bearer <access_token>` on management requests.

Names take 1–80 characters. Slugs take 2–63 lowercase alphanumeric characters with optional single hyphens between groups. Organization and project PATCH take both name and slug. Membership PATCH takes role. Send the quoted version from the item or ETag in `If-Match`, for example `"1"`. Membership IDs are user IDs. Lists take only limit and cursor. All tenant writes append an audit event in the same transaction.

| Method and path | Input and result |
| --- | --- |
| POST /auth/register | email, password and name. Return generic 202 and send verification challenge. |
| POST /auth/verify | Required `token` (32–128 characters) and `password`. Return 204 only for the matching pending registration. Sign in separately. |
| POST /auth/login | email and password. Return 200 with access_token, expires_in and user. Set secure refresh cookie. |
| POST /auth/refresh, POST /auth/logout | PostgreSQL only. Require a secure cookie and CSRF checks. Refresh accepts a valid refresh cookie even after access JWT expiry. Rotate it and return 200 with access_token and expires_in. Logout revokes the family, clears the cookie and returns 204. |
| POST /auth/password/forgot, POST /auth/password/reset | Email produces uniform 202. Token and new password consume the challenge and revoke sessions with 204. |
| GET /me/sessions | Return only the caller's active session families. Use the paginated response below with Cache-Control no-store. |
| DELETE /me/sessions/{id} | Revoke the caller's session family by the listed ID. Return 204. Clear the cookie when revoking the current family. Unknown or foreign IDs return 404. |
| GET /me, GET /organizations | Profile and memberships. Switching organizations changes the path and local query scope. |
| POST /organizations, GET or PATCH O | name and slug. Creator becomes owner. Updates return versioned settings. |
| GET O/members, PATCH or DELETE O/members/{user_id} | List, set role or remove. Reject loss of final owner with 409. |
| GET or POST O/invitations, DELETE O/invitations/{id} | Invite by email and permitted role, list safe status or revoke. |
| POST /invitations/accept | Verified user submits matching single-use token. Return membership. |
| GET or POST O/projects, GET, PATCH or DELETE P | List or create by name and slug, read, edit or archive. |
| GET O/audit | Owners and administrators can read scoped action, actor, target, optional role, request ID and event timestamps. |

Verification links expire after 30 minutes. If several registrations share an unverified address, each link accepts only its own password. Success activates that registration's name and password and invalidates outstanding links. Missing or malformed fields return 422. A wrong password, expired link or used link returns 400 with `invalid_challenge`. A mismatch leaves the link usable until expiry. Each well-formed attempt counts toward both verification limits. Exceeding either returns 429 with `Retry-After`. Redis unavailability returns 503.

### Simulator setup

Use a verified owner or administrator bearer at `/api/v1`. O and P are the organization and project paths defined above. Supply JSON for POST, PATCH and PUT. For PATCH send the current quoted version in `If-Match`. Lists use the management pagination contract. Members can read enabled models. Provider configuration and key metadata are restricted to owners and administrators.

| Operation | Input and behavior |
| --- | --- |
| POST O/providers | `{"kind":"simulator","label":"Demo","slug":"demo","enabled":true}` returns 201. The default is disabled. The slug is immutable and cannot be `route`. An optional synthetic `credential` is write-only. No endpoint, host or URL field exists. |
| GET O/providers, PATCH or DELETE O/providers/{id} | Read safe metadata with `has_credential`. Change label, enabled or credential. Null clears a credential. DELETE disables the configuration and clears its credential. |
| POST O/providers/{id}/test or /discover | Send `{}`. Test verifies the local envelope. Discovery returns text and compact model records. New records are disabled. Repeating discovery preserves activation. |
| GET O/models, PATCH O/models/{id} | Use the model UUID from discovery. Enable with `{"enabled":true}`. Optional `json_attempt_timeout_ms` and `first_token_timeout_ms` accept integers from 1 to 600000 or null. Each applies only to its own response mode. |
| GET or PUT P/models | Replace the project grants with `{"model_ids":["<model UUID>"]}`. Supply up to 100 distinct enabled model IDs. An empty list clears access. |
| POST P/keys | `{"label":"Example","scopes":["models:read","chat:write"],"model_ids":["<model UUID>"]}` returns 201 and includes `secret` once. Optional `expires_at` is a timezone-aware timestamp. An omitted or null model list follows the project grants. An empty list permits no models. |
| GET P/keys, PATCH or DELETE P/keys/{id} | List display prefix, status, last use, attempts and configuration. PATCH updates label, scopes, expiry or model restrictions. DELETE revokes with 204, including during Redis loss. Neither the secret nor digest is returned. |

Switch to the project bearer for GET `/v1/models` and POST `/v1/chat/completions`. List and generation require their respective scopes. Invalid, expired, revoked or archived-project credentials return 401, missing scope returns 403 and an unavailable or ungranted model returns 404. Generation requires Redis and PostgreSQL. For a model granted above, a minimal request is

```json
{"model":"demo/text","messages":[{"role":"user","content":"Hello"}],"max_completion_tokens":2}
```

The simulator returns `Simulated reply` with finish reason `length`, synthetic usage and `gateway.output_cap=2`. Its input estimate uses UTF-8 bytes plus four per turn. The context limit is 8192 and the output limit is 2048. Omit both caps for 512. Supplying both, nulls, unsupported fields or an invalid turn order returns 422. Exact names dispatch once. An explicit route may retry or switch candidates before the response starts. Use `stream:true` for [server-sent events](#streaming-and-failures). The simulator emits one word per delta. An optional `stream_options` object accepts only a strict boolean `include_usage`. Set it to true for a final summary with synthetic usage and gateway metadata. JSON requests reject that object. Timeouts and limits cannot be set by chat callers.

Each process permits eight active dispatches with at most four per provider configuration across JSON and SSE. Saturation returns 503 with `Retry-After: 1` and `x-should-retry: false` before an attempt is created. A malformed provider response returns 502 before commitment. After commitment an interruption ends with a safe error event when writable, without `[DONE]`.

### Project routes

Read `project_model_id` from `GET P/models` for each enabled grant. Owners and administrators publish with `POST P/routes` using the route example below. A 201 response includes the immutable policy, ID, revision and creation time. Posting the same alias creates another revision. `GET P/routes` lists revisions for project readers. A generation request snapshots the latest revision when it resolves `route/support`. The response names the selected public model. The caller cannot inject a policy or force a simulated failure.

Use 1 to 16 distinct project model IDs, integer tiers and ranks from 0 to 10000 and weights from 1 to 10000. Unknown or out-of-project grants return 404. A route with no visible candidates is hidden. Disabled grants and model restrictions apply again to each dispatch. JSON and SSE summaries expose `gateway.attempts` and `gateway.fallback`. Fallback means the dispatched model changed. The maximum is three attempts including at most one retry per candidate. Exact names dispatch once. A committed stream cannot switch candidates.

### Simulator accounting

O and P stand for the organization and project paths defined above. Amounts are synthetic USD. Send decimals as strings to preserve precision. Authorization is rechecked on each write. The server scopes all references and logs changed field names.

| Method and path | Input and effect |
| --- | --- |
| POST O/models/{id}/prices | Manage permission. Append a simulator rate revision with `source` set to `simulator`, `input_rate` and `output_rate` per million. Return 201 with a price UUID and effective time. The text simulator starts at 1 and 2 per million. Compact starts at 0.5 and 1. |
| GET or PUT O/limits, GET or PUT P/limits | Manage permission. PUT upserts `rules`. Use scope organization, provider or model at O and project or key at P. Each rule has a target UUID, a dimension of rpm or tpm and integer capacity and per_minute between 1 and 10000000. A changed rule has a new generation. |
| GET or PUT O/budget, GET or PUT P/budget | Readers see the current UTC month, spent, held and warning state. Managers set monthly_usd to a nonnegative decimal or null, mode to hard or soft and warning_fraction between zero exclusive and one inclusive. Defaults are uncapped, hard and 0.8. |
| GET O/requests/{request_id} | Readers get the simulated request, effective cost, pending flag, policy ID and ordered attempts. Request history includes final_status, final_reason and skipped_candidates. Attempts include selection_reason, failure_category, upstream_status, model and price IDs, period, outcome, hold and delivery evidence. A rejection before dispatch returns an empty attempts list and zero cost. Unknown and foreign IDs return 404. |

A hard denial uses HTTP 403 and `budget_exceeded`. A request larger than a bucket returns 422. Temporary exhaustion returns 429 with whole-second Retry-After, X-RateLimit-Limit, X-RateLimit-Remaining and X-RateLimit-Reset for the slowest bucket. Redis errors fail closed with 503. The gateway suppresses SDK retries on these errors. The JSON reply and opt-in stream summary report estimated_cost_usd and pending. Usage counters describe the selected attempt. Read the request detail again after a pending settlement.

### Planned gateway management

| Method and path | Input and result |
| --- | --- |
| POST P/playground/completions | Same schema and controls as chat, authenticated by membership. Use project plus user quotas. Comparison sends two separately billed requests with individual cancellation. |
| GET O/analytics | Filter by time, project, key, model or provider. Return totals, percentiles, histogram, time buckets and breakdowns. |
| GET O/requests | Filter by request ID, time, project, status, model, provider, category and key ID. Detail includes ordered attempts, routing reasons, timing, usage source and cost. |
| GET O/health | Scoped provider and model health, circuit state, recent failures and service readiness. |

### Browser and outage behavior

Browser authentication mutations require a trusted Origin and X-Nexus-CSRF header. Verification and recovery are delivered through the configured mail adapter. The refresh cookie is the only ambient credential. Management reads must ignore it for authorization and require the user bearer token.

During Redis outages, keep refresh, logout, session listing and authorized session, key, invitation and membership revocation reachable via PostgreSQL. Refresh still checks Origin, CSRF, account and family status, absolute expiry and PostgreSQL rate limits. Rotate atomically. Reject expired, revoked or reused credentials with 401 and commit family revocation on reuse. Invalid Origin or CSRF returns 403. Return 429 on refresh throttling and 503 on database failure. Never issue tokens before commit. Clear the cookie on valid logout even if storage fails. Return 503 for login, registration, verification, password recovery, invitation issuance and metered calls during Redis loss.

### Session discovery

`GET /api/v1/me/sessions` requires a current user bearer token. Scope by the authenticated user across their organizations, with no user ID parameter or administrator override. Return one row per unexpired, unrevoked family, newest first by creation time and ID. Bind cursors to the user. The opaque ID stays stable across rotations and matches the access token's sid. Only the following item fields may be returned. Omit token material, digests, raw IP addresses and user-agent strings.

```json
{
  "items": [
    {
      "id": "00000000-0000-4000-8000-000000000005",
      "created_at": "2026-12-20T09:00:00Z",
      "last_refreshed_at": "2026-12-20T09:10:00Z",
      "expires_at": "2027-01-03T09:00:00Z",
      "is_current": true
    }
  ],
  "next_cursor": null
}
```

The example is synthetic. last_refreshed_at is null before the first rotation. Pass the ID to `DELETE /api/v1/me/sessions/{id}` with the caller's bearer token.

### Usage reporting

Analytics counts each logical request once. Return success, failure, cancelled and rejected counts separately. Success and fallback fractions use dispatched requests as denominator. A fallback changes candidate, a same-model retry does not. Latency percentiles use completed dispatched requests including terminal errors. Sum the base and signed corrections for each attempt in its original period. Include effective usage source and revision in request detail. Return null for undefined rates and percentiles. Separate demo and live totals.

## Client inference

`GET /v1/models` requires `models:read`. Return an OpenAI-style list of enabled, authorized public model IDs and route aliases with object, owned_by and capability metadata. Describe alias guarantees using the intersection of approved candidates. Health is advisory and checked at dispatch.

`POST /v1/chat/completions` requires `chat:write`. Validate explicit model restrictions on every underlying candidate. Playground uses the same service. Prefix exact public names with a configuration slug and routes with `route/`. Reserve the route namespace. Pinned names receive one dispatch. No implicit provider substitution.

#### Route example

Example route configuration using synthetic IDs resolved from the demo catalog. The actual control API uses project model UUIDs.

```json
{
  "alias": "support",
  "strategy": "priority",
  "max_attempts": 2,
  "json_attempt_timeout_ms": 60000,
  "first_token_timeout_ms": 30000,
  "idle_timeout_ms": 30000,
  "max_total_timeout_ms": 600000,
  "candidates": [
    {"project_model_id": "00000000-0000-4000-8000-000000000001", "tier": 0, "rank": 1, "weight": 1},
    {"project_model_id": "00000000-0000-4000-8000-000000000002", "tier": 1, "rank": 1, "weight": 1}
  ],
  "same_candidate_retries": 0
}
```

Strategies are `priority`, `cost`, `latency`, `availability` and `weighted`. Order tiers ascending. In latency mode try unsampled candidates first, then increasing successful first-output latency. Put failures from the last 30 seconds behind both groups. Rank and stable ID break ties. Request and attempt decisions are internal and never expose alternate grants to callers. Enforce server bounds over policy settings. The example deliberately disables same-candidate retry to exhibit fallback.

### Timeout resolution

The route example shows defaults in milliseconds. For a non-streaming dispatch, `json_attempt_timeout_ms` defaults to 60000 and covers the entire attempt through receipt and validation of the complete JSON response. For a stream, `first_token_timeout_ms` defaults to 30000 and ends at the first usable token or valid terminal event. Both start when dispatch begins, including provider connection setup. Partial JSON, headers and heartbeats do not extend them.

Owners and administrators may set either field independently on `PATCH /api/v1/organizations/{org_id}/models/{id}`. Use positive integer milliseconds within server bounds. Return 422 for invalid values. An omitted PATCH field stays unchanged. Null clears that model override. Read configured values through the organization model catalog. Callers cannot set timeouts in chat bodies.

Resolve the applicable timer for each attempt using model override, then route setting, then server default. Pinned models skip the route setting. Clip the result to the remaining total. For example, a model with a 120000 ms JSON override and a 90000 ms first-token override uses those limits for pinned and routed requests. A fallback model without overrides inherits the route values.

After the first streaming event, apply the 30000 ms idle default and reset it only on meaningful progress. The 600000 ms total default begins at ingress, includes backoff and never resets. A pre-commit attempt timeout can trigger a permitted retry or fallback. A pinned request never changes model. Return 504 when the timeout is terminal before commitment. After commitment, use the stream error contract.

```json
{
  "model": "route/support",
  "messages": [
    {"role": "system", "content": "Answer briefly."},
    {"role": "user", "content": "Say hello."}
  ],
  "temperature": 0.2,
  "max_completion_tokens": 32,
  "stream": false
}
```

Allow one optional leading system message, then text user and assistant turns ending with user. Accept finite temperature in [0, 2] and top_p in (0, 1] only if supported. Require a positive integer output cap when supplied. The initial subset excludes multimodal content, tool calls, multiple choices, log probabilities, structured output, provider-specific flags and implicit truncation. Reject incompatible parameters explicitly.

Accept `max_completion_tokens` or legacy `max_tokens`. Reject both together with 422, even when equal. Normalize either to one output budget before capability checks, pricing and reservation. Enforce the cap across visible and reasoning tokens where applicable. Reject a model that cannot honor the budget. Default to 512 when omitted.

Accept `stream_options` only with `stream=true`. Support boolean `include_usage` (default false). Reject unsupported options, including `include_obfuscation`, with 422. This is a defined [Chat Completions subset](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create). The playground requests usage explicitly.

Synthetic fallback response with illustrative pricing only.

```json
{
  "id": "00000000-0000-4000-8000-000000000003",
  "object": "chat.completion",
  "created": 1798761600,
  "model": "demo-secondary/text",
  "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello!"}, "finish_reason": "stop"}],
  "usage": {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14},
  "gateway": {"usage_source": "reported", "estimated_cost_usd": "0.000016", "attempts": 2, "fallback": true}
}
```

Usage on the completion describes the selected response. Gateway cost covers known and estimated attempt charges. Include a pending flag while unresolved exposure remains. Normalize finish reasons to stop, length or content_filter. Treat unknown endings as explicit protocol failures. Request detail reflects any later adjustments.

## Retry ownership

The gateway owns retries. Emit `x-should-retry: false` on every terminal chat HTTP error, including local 429, exhausted provider failures and 504. Preserve it through the proxy. Keep Retry-After for a deliberate future request. Never relay conflicting provider retry hints. Once headers are sent, report interruptions in the stream.

This header is an SDK hint. It cannot reach a caller on a lost connection or local timeout. Configure official Python clients with `max_retries=0` and JavaScript clients with `maxRetries: 0`. Align client and proxy timeouts with the gateway windows and disable POST replay in intermediaries. Repeating a POST creates new billable work. The gateway does not guarantee deduplication across client requests. See the [SDK verification plan](TESTING_STRATEGY.md).

## Streaming and failures

For `stream=true` use `text/event-stream` with UTF-8 JSON data frames separated by a blank line. Each chunk carries stable id, created, resolved model, object `chat.completion.chunk` and choices with index and delta. Send a finish chunk. With `stream_options.include_usage=true`, set usage to null on earlier chunks and send one final summary with empty choices, usage and gateway metadata before `data: [DONE]`. Otherwise omit the summary and end with the same marker. Internal accounting runs either way.

Disable proxy buffering. Cancellation closes the transport. Never retry after downstream headers. A midstream idle or total timeout sends an error data frame if writable and closes without a success marker. An interrupted stream may lack the final usage chunk. Clients must treat a missing success marker as incomplete.

```json
{
  "error": {
    "type": "rate_limit_error",
    "code": "project_rpm",
    "message": "Project request limit reached.",
    "request_id": "00000000-0000-4000-8000-000000000004"
  }
}
```

| HTTP | Meaning and handling |
| --- | --- |
| 400, 413, 415, 422 | Malformed JSON, oversized body, wrong media type or unsupported schema, option or context. No retry. |
| 401, 403, 404, 409 | Credential, authorization, lookup or state conflict. Use 403 budget_exceeded for hard denial. |
| 429 | Rate rejection. Send Retry-After in whole seconds and X-RateLimit-Limit, X-RateLimit-Remaining and X-RateLimit-Reset (seconds until refill) for the binding bucket. Return 422 for intrinsically impossible token requests. |
| 502 | Upstream credential, protocol or terminal upstream failure. Do not blame client authentication for invalid provider secrets. |
| 503, 504 | No eligible healthy provider, unavailable dependency or elapsed deadline. Never automatically replay a committed stream. |

`GET /health/live` reports process liveness. `GET /health/ready` requires PostgreSQL, current migrations and Redis for metered traffic. `GET /health/ready/access` requires PostgreSQL and current migrations only. Keep a reachable ingress path for refresh, session discovery, logout and revocations when general readiness returns 503. Expose no public infrastructure details. `GET /metrics` is private and reserved for Prometheus.
