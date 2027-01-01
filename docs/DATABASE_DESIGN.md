# PostgreSQL design

[0006_metering](../apps/backend/migrations/versions/0006_metering.py) follows `0005_decisions` and adds synthetic model_prices, scoped rate_limit_policies, budgets, budget_periods, metered_attempts, budget_reservations, usage_events, token_settlements and adjustment_grants. Pre-upgrade requests remain readable with null metering fields. Upgrade seeds prices and uncapped tracking budgets. It assigns no retroactive spend to earlier requests. Back up the database before upgrading. The down migration refuses to discard accounting history.

The composite attempt identity ties the request, organization, model and price together. Every new dispatch has one attempt ID, two budget reservations, one usage history and one token target. Both periods record the same economic charge. Adding organization and project balances together double counts it. Corrections lock the request and attempt before the parent and child budgets and post to the original period. Each event records signed differences, a revision, an idempotency key and evidence metadata. The [actual posting code](../apps/backend/app/usage/ledger.py) is shared by responses, the worker and the CLI.

The metering reservation exists before quota admission. Its generated dispatch_id references a matching provider attempt only after intent. A denied debit closes the reservations with zero spend and no provider attempt. The original request retains its denial reason.

Revision [0005_decisions](../apps/backend/migrations/versions/0005_decisions.py) adds selection_reason, failure_category and nullable upstream_status to provider_attempts. Legacy rows retain all original fields. The latest ordinal supplies a historical outcome, with unfinished work marked unknown. The migration labels historical decisions legacy and leaves unobserved upstream status null.

gateway_requests adds final_status, final_reason and skipped_candidates. The latter is a JSON array of project grant IDs and controlled reasons. The application can update only these three new request columns and the permitted attempt result fields. An authenticated rejection can have zero attempts. Unauthenticated calls have no trusted tenant and remain in request logs. Downgrading this revision drops the new diagnostics.

Revision [0005_routing](../apps/backend/migrations/versions/0005_routing.py) copies the original ID, tenant, project, key, creation timestamp and stream mode into gateway_requests, then links each legacy provider_attempts row at ordinal 1. The first dispatch retains the request UUID. Subsequent attempts have independent UUIDs. A composite foreign key enforces matching tenant, project, key and mode. Unique (request_id, ordinal) and ordinals 1 through 3 protect the dispatch bound. The runtime role may select and insert request and policy records. Attempts retain their restricted terminal updates.

A request records the exact routing_policies revision or null for an exact model. Revisions are append-only and scoped by organization, project and alias. Count requests from gateway_requests and dispatches from provider_attempts. The migration refuses downgrade when policy data or multi-attempt groups would be lost. Restore a pre-upgrade backup for that rollback. The isolated verifier compares every original attempt field after upgrading a populated Phase 4 database.

Alembic revision `0002_identity` follows `0001_foundation`. It implements the identity, session, throttle, organization, project and audit tables. Session and audit event tables allow the runtime role to insert and read only. Rehearse destructive downgrades only in the isolated verifier.

Revision [0004_transport](../apps/backend/migrations/versions/0004_transport.py) adds `streaming` and the terminal outcome `cancelled` to provider_attempts. The effective timeout is the JSON or first-token budget in milliseconds according to the response mode. A normal disconnect finalizes the existing attempt in a separate short transaction. Failure, timeout and disconnect do not fabricate token counts. A downgrade maps cancelled attempts to failed before restoring the earlier constraint.

Revision [0003_gateway](../apps/backend/migrations/versions/0003_gateway.py) adds provider_configurations, models, project_models, gateway_api_keys, key_models and provider_attempts. Model grants retain disabled rows for foreign keys. The restricted flag distinguishes an unrestricted key from an explicitly empty allowlist. Composite references prevent a key from pointing to a sibling project's grants. At revision 0003 an attempt used the server request UUID as its primary key because the pinned simulator permits one dispatch. Only outcome, timing and usage fields can be updated by the runtime role. A process crash can leave a started attempt. Pricing, recovery and settlement remain future work.

The PostgreSQL 18 image initializes a standalone nexus_app role on a fresh volume. The separate migration identity applies 0001_foundation and grants SELECT on alembic_version to nexus_app. Downgrading to base removes the grant. Readiness compares the returned version to the packaged head. Mount the PostgreSQL 18 volume at /var/lib/postgresql per the [official image instructions](https://hub.docker.com/_/postgres).

```mermaid
erDiagram
    USERS ||--o{ USER_SESSIONS : owns
    USER_SESSIONS ||--o{ SESSION_EVENTS : records
    USER_SESSIONS ||--|{ REFRESH_TOKENS : rotates
    USERS ||--o{ ACTION_TOKENS : verifies
    USERS ||--o{ ORGANIZATION_MEMBERSHIPS : joins
    ORGANIZATIONS ||--|{ ORGANIZATION_MEMBERSHIPS : grants
    ORGANIZATIONS ||--o{ ORGANIZATION_INVITATIONS : issues
    ORGANIZATIONS ||--o{ PROJECTS : contains
    PROJECTS ||--o{ GATEWAY_API_KEYS : issues
    ORGANIZATIONS ||--o{ PROVIDER_CONFIGURATIONS : controls
    PROVIDER_CONFIGURATIONS ||--o{ MODELS : offers
    MODELS ||--o{ MODEL_PRICING : prices
    PROJECTS ||--o{ PROJECT_MODELS : enables
    MODELS ||--o{ PROJECT_MODELS : permits
    PROJECTS ||--o{ ROUTING_POLICIES : defines
    ROUTING_POLICIES ||--|{ FALLBACK_RULES : orders
    PROJECT_MODELS ||--o{ FALLBACK_RULES : targets
    ORGANIZATIONS ||--o{ RATE_LIMIT_POLICIES : limits
    ORGANIZATIONS ||--o{ BUDGETS : sets
    BUDGETS ||--o{ BUDGET_PERIODS : accrues
    PROJECTS ||--o{ GATEWAY_REQUESTS : receives
    GATEWAY_API_KEYS o|--o{ GATEWAY_REQUESTS : authenticates
    GATEWAY_REQUESTS ||--o{ PROVIDER_ATTEMPTS : tries
    PROJECT_MODELS ||--o{ PROVIDER_ATTEMPTS : serves
    MODEL_PRICING ||--o{ PROVIDER_ATTEMPTS : quotes
    PROVIDER_ATTEMPTS ||--o{ BUDGET_RESERVATIONS : holds
    BUDGET_PERIODS ||--o{ BUDGET_RESERVATIONS : protects
    PROVIDER_ATTEMPTS ||--o{ USAGE_EVENTS : incurs
    PROVIDER_ATTEMPTS ||--o| TOKEN_SETTLEMENTS : reconciles
    ORGANIZATIONS ||--o{ AUDIT_EVENTS : records
```

## Keys and access paths

Use UUID primary keys, UTC timestamptz creation timestamps, and updated_at plus a monotonically increasing version on mutable configuration. Use NOT NULL unless explicitly optional. Use checked enums or CHECK constraints for state, role and provider types. Store a canonical form for email and slug uniqueness. Use bound queries.

Each tenant row carries org_id. Expose UNIQUE(org_id, id) on scoped parents and reference both columns together. For project-bound children, use UNIQUE(org_id, project_id, id) on parents such as keys, policies and requests and matching composite foreign keys. A valid foreign ID from a second tenant or project must fail even if a handler forgets to check it. Query permissions must still constrain reads. Index referencing columns and common filters. No arbitrary tenant column may be supplied in a write body.

| Relation | Important fields and invariants |
| --- | --- |
| users | email_canonical unique, name, password_hash, verified_at optional, disabled_at optional, session_version |
| user_sessions | One family per login. UUID id is the user-visible session ID and JWT sid. Store user_id, session_version, created_at, absolute expires_at, optional last_refreshed_at and revoked_at. Index (user_id, created_at DESC, id DESC) for unrevoked rows. |
| session_events | Family ID, event type, occurrence time and request ID. Append logout, revocation and reuse detection in the family transaction. Keep these user-level events out of organization audit views. Purge with expired family history. |
| refresh_tokens | family_id references user_sessions, unique digest, expires_at, consumed_at and revoked_at optional, optional unique predecessor_id within the same family. One live successor per family. Retain consumed rows for replay detection. |
| refresh_rate_limits | PostgreSQL counters by keyed digest of trusted address or family and window start. Unique (scope, subject_digest, window_start), nonnegative count and indexed expiry for bounded cleanup. No raw credentials or addresses. |
| action_tokens | user_id, email_canonical, purpose (verify or reset), unique digest, expires_at, optional used_at. A verification challenge binds a pending name and password hash to that registration. Consuming it clears competing pending values under the user lock. |
| organizations | unique slug, name, status. Create owner membership in the same transaction. |
| organization_memberships | unique (org_id, user_id), role, joined_at. Index (user_id, org_id). Serialize owner changes on organization row. |
| organization_invitations | email_canonical, role, inviter_id, unique digest, expires_at, state. One pending invite per org and email via partial index. Close expired records before reissue. |
| projects | slug unique within org, name, status. Archiving prevents dispatch. |
| gateway_api_keys | project_id, label, display_prefix, unique digest, scopes, optional model restrictions, optional expires_at, revoked_at and last_used_at, creator_id. Maintain last use with a monotonic update. |
| provider_configurations | name and slug unique within org, kind, approved endpoint identifier, encrypted secret envelope with key version where required, breaker threshold and recovery timeout, enabled, last_check_at and safe status optional. No user-entered host. |
| models | provider_config_id, upstream_name, tenant-unique public ID, context and output caps, supported parameters and stream capability, nullable positive json_attempt_timeout_ms and first_token_timeout_ms overrides, enabled, discovery time. Unique per configuration and upstream name. |
| project_models | unique (org_id, project_id, model_id). Explicit opt-in. Disable retained rows instead of deleting historical targets. |
| model_pricing | model_id, effective_from, input and output USD per million as numeric(24,12), source. Unique (model_id, effective_from), nonnegative. Latest applicable immutable revision wins. |
| routing_policies | project_id, alias, revision, strategy, json_attempt_timeout_ms, first_token_timeout_ms, idle_timeout_ms, max_total_timeout_ms, attempt limits, active. Unique alias per project and revision, one active revision per alias. Breaker settings belong to the provider configuration so routes share health consistently. |
| fallback_rules | policy_id, project_model_id, tier, rank, positive weight. Unique candidate per policy and unique (policy_id, tier, rank). Require same project and at least one candidate on activation. |
| rate_limit_policies | One organization default or exactly one optional project, key, configuration or model target. Positive capacity and refill per minute per dimension. Partial unique indexes per scope and dimension. |
| budgets | Organization scope when project_id absent, otherwise project scope. One per scope via partial unique indexes. Optional monthly cap, mode, warning fraction in (0,1]. Keep uncapped rows to measure current spend before a limit is set. |
| budget_periods | Unique (budget_id, month_start_utc), spent, held and warning state. Nonnegative totals. Index for month reporting. |
| gateway_requests | Server request ID, project_id, exactly one of key_id or playground user_id, requested target, optional policy revision, demo flag, status, safe reason, started_at, optional first_byte_at, finished_at and duration_ms. |
| provider_attempts | request_id, ordinal, project_model_id, matching price_id, decision reason, estimated input, output cap, state, effective timer type and milliseconds, timing, safe failure category and optional upstream status. Unique (request_id, ordinal). |
| budget_reservations | attempt_id, period_id, amount, state, lease_until, optional settled_at. Unique (attempt_id, period_id). Index unresolved leases. Enforce scope matches the request. |
| usage_events | attempt_id, event_type, revision, event_key, signed input, output and USD deltas, source, observed_at, optional evidence reference. Unique (attempt_id, event_key) and (attempt_id, revision). One base per attempt via partial unique index. Corrections reference that base. |
| token_settlements | Unique attempt_id, original bucket identifiers and policy versions, precharge, desired total, revision, applied revision, expiry and retry status. Index pending work. Updated with the ledger to hand off durable refund work to Redis. |
| audit_events | org_id, actor type and ID, action, target type and ID, request ID, outcome, allowlisted changed fields. Append only. Global sign-in failures go to separate operational counters. |

Use relational links for key model restrictions when configured. Use bounded arrays or JSON for small capability and scope sets with schema validation. Do not store raw upstream JSON, message text, completions, cookies or plaintext credentials. Derive total tokens from components. Store elapsed times from a monotonic clock.

Index requests on (org_id, started_at DESC, id DESC), also by project, key and status with time. Index attempts by model and time, events by time and attempt, audits by org and time. Use keyset pagination. Aggregate request outcomes before joining one-to-many data to avoid multiplying request counts.

## Reservation and accounting protocol

1. Create tracking budgets when creating the organization and project. Pick the UTC month at dispatch planning. A retry in a new month receives a fresh period. Keep the old attempt attributed to its own month. Select the model price effective at attempt time.
2. Estimate input conservatively including adapter framing and bound output by a server-enforced cap. Compute USD as (input × input rate + output × output rate) / 1,000,000 with Decimal. Round holds upward to 12 places and final charges once at ledger precision. Missing prices exclude metered routes. A zero price must be explicit. Reject hard-cap routes without a defensible upper bound.
3. In a short transaction, lock request, then organization and project budgets in that order. Insert missing periods using unique constraints and lock the period rows in the same order. For each hard budget require spent + held + proposed ≤ cap. On failure roll back both holds. Otherwise insert the planned attempt and one hold per period, increment both held balances and commit. Soft budgets allow excess and emit a deduplicated warning. Use the same lock order for edits and settlement.
4. Persist dispatch intent before network I/O. Every writer locks request, attempt, budgets and original periods in that order. A repeated event key with identical data returns its recorded result. Reject conflicting reuse. With no base event, post the best available counts and charge once, decrement both held balances, add the charge to both spent balances and close the holds atomically. Keep the two scope totals separate in reporting.
5. Unsent work settles at zero. For a possible charge after a timeout, crash or disconnect, retain the hold until reliable usage arrives or the lease expires. Set the lease beyond the request's maximum total time plus cleanup grace. Recovery rechecks dispatch state and lease under lock, posts a conservative estimated base for uncertain work, and marks orphaned requests interrupted. If a report won the race, recovery skips it.
6. A late verified report replaces an estimate economically, even after settlement. Compute the current totals by summing the base and all corrections. Price the new absolute counts with the attempt's original price revision. Append a correction for **new totals minus current totals** in input, output and USD. Apply the signed USD difference to spent in both original periods in the same transaction. Leave held, closed reservations and request outcome unchanged. Record a zero delta when only the source changes. Aggregate by attempt month even if the observation arrives next month.
7. Allow automatic promotion from estimated to reported once. Ignore stale estimates and identical reports. Flag conflicting reports for review. Require an expected revision for manual reconciliation and prevent a delayed provider event from overriding a manual resolution. Require nonnegative resulting counts and cost. Every posting updates the durable token settlement target, warning state and audit history in the same transaction. Block further hard-cap calls on an overrun. Provider invoices may differ due to tokenization, pricing tiers or additional processing.

**Synthetic concurrency example.** With USD 0.010 left and two simultaneous USD 0.007 holds, only one may commit. If its actual charge is USD 0.004, USD 0.006 remains. Replaying settlement must leave USD 0.006. A project denial must also leave the parent balance unchanged.

**Late report example.** If recovery first spends USD 0.007 and the provider later confirms USD 0.004, append USD −0.003 to that attempt. Each original period now shows USD 0.004 spent for it, with zero held. Redelivery has no effect. A later verified upward adjustment uses the same delta rule.

## Recovery and manual reconciliation

Compose starts the backend image as `python -m app.usage.recover --interval-seconds 60`. It has the runtime database and Redis credentials on the private network. A heartbeat older than 180 seconds fails health. The `--once` command runs a bounded scan. Workers claim the parent with SKIP LOCKED and recheck the attempt under lock. SQL commits precede Redis delivery. A missing token receipt sets needs_review. Operators can inspect backlog age from token_settlements.updated_at and expired leases from metered_attempts. The scan logs counts and exception classes.

For a verified correction, a privileged operator runs the offline CLI from the backend environment. This synthetic example proposes absolute totals.

```text
python -m app.usage.adjust --org ORG_ID --attempt ATTEMPT_ID --expected-revision 1 --event-id review-42 --input-tokens 12 --output-tokens 2 --reason provider_report --evidence-ref case-42 --dry-run
```

Replace `--dry-run` with `--apply` to commit. Require exactly one mode. Derive operator identity and authorized scope from the authenticated execution environment. Validate org ownership, evidence, revision and nonnegative counts. Show the computed delta and period before approval. Applying runs the same posting transaction, including the unique event check before revision validation. Audit actor, reason, evidence reference, event ID, old and new totals and period. Never accept a direct balance edit.

### Operator authentication

The [CLI](../apps/backend/app/usage/adjust.py) reads the PostgreSQL login from session_user. A DBA provisions a distinct reconciliation account, scopes it by organization through adjustment_grants and grants only the statement permissions shown in the [disposable operator check](../scripts/verify.py). The runtime and migration logins cannot perform manual postings. Keep operator credentials outside application containers and use a trusted console. Pass opaque reason, event and evidence IDs up to 64 characters. Inputs are absolute nonnegative counts limited to the reserved input and output maximum. Use ASCII letters, digits, hyphens and underscores in references. The preview shows the month, prior totals and signed differences. Approval posts only if the expected revision still matches. Identical replay returns the prior event. A stale revision or conflicting event ID returns 409. A manual resolution takes precedence over later automatic reports.

### Lease and receipt inspection

Use `docker compose ps recovery-worker` to check process health. The bounded scan claims at most 50 expired attempts and reads at most 50 unapplied token revisions per pass. A missed delivery leaves desired greater than applied. Inspect `token_settlements.needs_review` when admission evidence was lost. A manual adjustment can correct money even if rate history has expired. A token review does not reopen a hold.

A month boundary creates a fresh pair of tracking rows. To reproduce a correction, stop the operator after preview, update the model price, then apply the same totals against the original revision. Read the original period on the attempt. A dated reservation selects the old price ID even when the model has since been repriced. The worker's query selects the oldest expired lease under the request lock, rechecks eligibility and commits before attempting token delivery.

## Lifecycle and recovery

Proposed retention pending review is 30 days for detailed request and attempt diagnostics, 180 days for audit history and 13 months for usage and financial lineage. Strip expired diagnostic fields while retaining minimal request, attempt, price and actor references required by the ledger. Purge expired action tokens promptly and refresh families after replay windows close. Archive or pseudonymize referenced entities. Restrict cascading deletes against financial history and unresolved holds.

Use a separate migration role. Test upgrade on empty and populated databases plus restore from an encrypted backup into an isolated environment. Check foreign keys, migration head, open holds, event sums and secret decryption before resuming traffic. A restored database may predate revocations. Invalidate sessions and verify key revocations against a trusted record or rotate affected keys before reopening.
