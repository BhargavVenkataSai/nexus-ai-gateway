# Nexus AI Gateway architecture

**Phase 6 boundary.** Caddy serves the account app at / and health at /status. It proxies /api/v1, /v1 and /health to FastAPI and replaces the client address header on management requests. The backend has no published port. PostgreSQL owns identities, tenant state, audits, refresh throttles, project keys, catalog grants and simulator attempts. Redis enforces authentication limits, invitation throttles, project quotas and retry allowances. It also coordinates breaker admission and caches recent successful first-output latency. Generation checks shared health, then enforces configured quota rules before dispatch. Access refresh and key revocation use PostgreSQL independently.

GET /v1/models and POST /v1/chat/completions share visibility rules in [inference.py](../apps/backend/app/api/inference.py). [Gateway](../apps/backend/app/gateway.py) owns one HTTPX client per lifespan, bound to the in-memory simulator. Capacity is shared by JSON and SSE. Exact model IDs stay pinned. A project alias resolves to one immutable policy revision and up to three sequential simulator attempts. The model supplies the mode-specific timer. A separate absolute deadline starts at ingress.

Direct ASGI sends apply backpressure. The disconnect watcher cancels the active task. On exit the simulator response closes, the attempt receives a terminal outcome in a bounded transaction and the process releases its capacity. The gateway emits a usage summary only on request. The diagrams below also show future accounting and live transport components.

The browser holds access tokens in memory, serializes cookie rotations using Web Locks and loads tenant data under organization-specific query keys. A development mailbox delivers links through a private temporary filesystem. See the [local walkthrough](../README.md), [decision record](DECISIONS.md) and [verification evidence](PROGRESS.md). The diagrams below include planned inference and accounting services.

The current Compose stack binds only localhost HTTPS. Caddy serves the React build and forwards all three /health paths. The API container health check uses liveness so general readiness failures do not remove the access route. A one-shot migration container runs first. The API opens async pools during lifespan, uses concurrent two-second dependency checks and releases clients on shutdown. Recovery remains disabled.

## Product contract

Application teams use one project key to discover permitted models and submit text chat. Operators manage access, destinations, resilience and spending in a browser. A local installation must demonstrate a real gateway request with deterministic provider failure and recovery without external credentials.

| Requirement | Acceptance evidence |
| --- | --- |
| Identity and tenancy | Register, recover access, join and switch organizations, create projects, change roles and list and revoke personal sessions. Cross-tenant reads and writes fail. |
| Delegation | A scoped, expiring project key works until revocation. Its secret appears once. A browser user can run the playground without retrieving that key. |
| Inference | Discover enabled models, explicitly choose a model or route, enforce capabilities, normalize JSON and stream deltas, cancel safely. |
| Resilience | Replay only eligible failures within bounds. Observe each attempt, routing reason, breaker transition and final outcome. |
| Spend control | Share limits across workers. Enforce both monthly budgets concurrently, record price versions and distinguish known usage from estimates. |
| Operations | Explain a request from its ID, chart actual usage and latency, inspect health, and audit changes without storing conversation content. |
| Delivery | Reproduce a local demo from a clean checkout, run offline provider tests, migrate and restore a database, and show measured performance separately from upstream time. |

## Deployment and trust boundaries

One deployable Python application owns both management and inference. Each process has its own connection pools and concurrency caps. PostgreSQL and Redis coordinate replicas. The [recovery worker](../apps/backend/app/usage/recover.py) runs in its own backend process on the private store network. Each minute it claims expired work in PostgreSQL and reconciles outstanding token targets with Redis. PostgreSQL owns spend and revision history. Redis owns ephemeral quota admission.

```mermaid
flowchart LR
    B[Browser] --> W[Same-origin web server and React SPA]
    W --> H[FastAPI HTTP boundary]
    C[Client application] --> H
    subgraph Gateway
        H --> A[Authenticate and authorize]
        A --> M[Management services]
        A --> G[Inference orchestrator]
        G --> R[Eligibility and route selection]
        G --> L[Limits and reservations]
        G --> P[Provider adapters]
        P --> N[Normalize and stream]
        N --> U[Usage settlement]
        N --> H
    end
    A --> DB[(PostgreSQL)]
    M --> DB
    U --> DB
    L --> DB
    L --> K[(Redis)]
    J[Recovery worker] --> DB
    J --> K
    R --> K
    P --> E[Approved remote APIs or optional Ollama]
    P --> D[Local demo simulators]
    H --> T[Sanitized telemetry]
    S[Prometheus] -->|scrape| T
    F[Grafana] --> S
    T --> O[Optional OTLP receiver]
```

The web server serves static assets and proxies API requests without buffering streams. Only the ingress is public in a deployed environment. Metrics, data stores, management infrastructure and the optional local model endpoint stay on private networks. React never contacts a provider. Only explicitly allowed destinations receive prompt content.

Use a dedicated local demo profile with isolated storage, synthetic prices, a local test inbox and two simulator configurations. Reject remote providers in this profile and reject simulated providers in live mode. A scenario switch controls the next primary failure without changing the public chat schema. Restrict that switch to local test tooling. Show a persistent demonstration label in the UI and include the mode in telemetry.

## Code ownership

Use the requested monorepo rooted at the existing workspace. The following are planned paths under `apps/backend/app/`. Keep domain services callable from both HTTP and background recovery. Dependencies point from handlers to services to persistence or adapter interfaces.

| Module | Owns | Boundary |
| --- | --- | --- |
| api, core | FastAPI routes, Pydantic schemas, settings, body caps, request IDs, error mapping and lifespan | No SQL or upstream payload translation in routes |
| auth, organizations | Session families, rotation, PostgreSQL refresh limits, invitations, authorization, project keys, membership and project lifecycle | Return a verified principal and tenant context |
| db | Async SQLAlchemy sessions, repositories and transaction boundaries | Alembic revisions live under backend/migrations |
| gateway | Request state, timeout budgets, cancellation, retries, stream commitment and finalization | Only module coordinating multiple provider attempts |
| providers | Secret resolution, discovery, validation, health, HTTPX transport and normalization | No adapter-level retries or routing |
| routing | Policy validation, candidate ordering, health state, probe leases and recent latency | Immutable plan for one request, recheck safety before each dispatch |
| rate_limiting | Atomic Redis admission scripts and response metadata | No per-process quota fallback |
| budgets, usage | Pricing, holds, reconciliation, ledger, request history and aggregates | Own monetary writes and idempotency |
| observability | JSON logs, traces, metrics and allowlisted fields | No request bodies or authorization values |

In `apps/frontend/src/`, React Router owns navigation and protected layouts. Feature pages use typed services, TanStack Query for server state, React Hook Form and Zod for mutation validation, and Recharts for real aggregates. Prefer component state for short-lived inputs. Use Zustand only for justified shared UI state. Keep shared accessible controls in components, stream handling in hooks and DTOs in types. Use strict TypeScript, Vite, Tailwind and shadcn/ui. Clear tenant-specific caches, selections and streams on switch or logout.

## One completion

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant K as Redis
    participant D as PostgreSQL
    participant P as Candidate provider
    C->>G: Bearer plus bounded chat request
    G->>D: Resolve scope, policy, prices and request ID
    G->>K: Debit logical RPM and read shared health
    loop Eligible attempts until success, commitment or deadline
        G->>D: Reserve both scopes and record planned attempt
        G->>K: Admit dispatch RPM, token precharge and breaker probe
        G->>D: Persist dispatch intent
        G->>P: Send within remaining time
        alt Eligible transient failure before commit
            P-->>G: Failure
            G->>D: Record attempt and settle or retain exposure
            G->>K: Update health and reconcile known token usage
        else Response starts
            P-->>G: Valid JSON or first usable stream event
            G-->>C: Forward stream if requested
            G->>D: Settle usage and finalize outcome
            G->>K: Reconcile tokens and update health and latency
            G-->>C: Return JSON or terminal event
        end
    end
```

1. Apply ingress limits and assign a server ID even on rejection. Authenticate first, validate the schema and resolve the exact project, scopes and permitted model set. Record authenticated completion outcomes including rejections. Keep anonymous failures in sanitized operational counters.
2. Consume logical organization, project and key RPM quotas once. Filter by authorization, enabled credentials, provider restrictions, context headroom, parameter and stream support, pricing and breaker state. An exact model stays pinned. A route may contain only explicitly approved alternatives.
3. Order candidates within each fallback tier. Priority uses rank, cost uses the priced input estimate plus output cap, latency tries unsampled candidates before measured ones and puts recent failures last for 30 seconds, availability prefers healthy closed circuits over eligible probes, and weighted selection samples positive weights without replacement. Break equal scores by rank then stable ID. Skip unaffordable alternatives only within the approved route.
4. Reserve for each potential billable dispatch in a short transaction. Before sending, recheck revocation, remaining time, token and provider/model quotas, bounded capacity and breaker admission. Release unsent holds and refund any token precharge on denial. Record skipped reasons. A Redis rejection may consume a logical quota even if no provider receives a call. No cross-store transaction is assumed.
5. Start the monotonic total budget at ingress. The default is 600 seconds across queueing, attempts, backoff and output. Each JSON dispatch has 60 seconds by default to connect, read and validate the complete result. Each streaming dispatch has 30 seconds by default to produce a usable first token or valid terminal event. Resolve `json_attempt_timeout_ms` and `first_token_timeout_ms` independently for the selected model on each dispatch. Prefer a model override, then a route setting, then the server default. Pinned models skip the route setting. Clip to the remaining total and record the effective timer. After stream output begins, use a 30-second idle gap between meaningful content or finish events. Partial JSON, heartbeats and metadata do not restart timers. Bound pool, connect and write waits and align proxy and transport read timeouts with the resolved limits.
6. Permit at most three total dispatches and one same-candidate retry by default. Use full jitter up to the lesser of 2 seconds and 200 ms times two to the retry index. Honor provider delays only if they fit. Cap retry traffic per configuration in Redis. A JSON attempt or first-token timeout before commitment may advance the plan within the original total. Never retry total expiry, cancellation, invalid input, permission failures, policy blocks or exhausted funds.
7. Buffer only bounded initial protocol events until a valid content delta or valid terminal event. Before sending HTTP headers, eligible transport failures, timeouts, selected 429 and transient 5xx responses may advance the plan. Once committed, close with an explicit stream error if possible. Never splice streams. Close the HTTPX response on disconnect, release capacity and finalize in bounded cleanup. Preserve uncertain spend for reconciliation. Send `x-should-retry: false` on terminal HTTP errors. For lost responses, configure client retries off as described in the [API contract](API_SPECIFICATION.md).

## Shared state and failure semantics

- **Breakers** use atomic Redis transitions scoped by organization, provider configuration and model. Start CLOSED. Five consecutive eligible failures open for 30 seconds by default. On expiry admit one leased HALF_OPEN probe. Success closes and resets, failure reopens. Expired probes permit a new bounded probe. Generation tokens prevent late results from closing a newer circuit. Invalid keys, bad input, cancellations and tenant quota responses do not count as outages. Respect provider throttling separately. Report disabled, unknown and unhealthy distinctly.
- **Rate limits** use short atomic Lua scripts with Redis TIME, clamped elapsed time and fixed-point balances. The test harness alone may substitute a timestamp in a separate wrapper around the same arithmetic. Refill up to capacity, test all buckets in a group and debit all or none. Return the longest wait. Use a common organization hash slot. Charge logical RPM once, provider/model RPM per dispatch and optional token quotas for each attempted generation. RPM is never refunded.
- **Token refunds** precharge estimated input plus the output cap at every applicable scope before dispatch. Reject intrinsically impossible requests. Store a Redis receipt per attempt containing original bucket generations, charged tokens and last applied revision. On settlement, atomically refill each matching bucket, credit charged minus actual input and output, clamp at capacity and update the receipt. Use zero for unsent work and retain the conservative charge for unknown usage. Higher actual usage creates a debit, allowing debt to delay future admission.
- **Delivery** uses a [durable settlement target](DATABASE_DESIGN.md) per attempt. Apply absolute totals in revision order, ignoring older or duplicate revisions. Attempt immediately after commit and retry pending work from the recovery worker. Redis computes differences from the last applied target. Keep receipts and bucket generations for the maximum call duration plus a bounded reconciliation window. Expire idle buckets only after full refill. Never credit missing, expired or replaced receipts or buckets. Flag unmatched work for review. Late monetary corrections remain valid after rate history expires.
- **Redis outages** return 503 for login, other Redis-throttled identity actions and metered calls. Use independent PostgreSQL readiness at `/health/ready/access` for refresh, logout, personal session discovery and authorized session, key, invitation and membership revocation. Route these operations independently of general readiness and Redis middleware. A valid refresh cookie can rotate after the ten-minute access JWT expires. Require Origin and CSRF checks, PostgreSQL throttling, locked rotation and reuse detection. Management requests still require a current bearer and fresh permission checks.
- **PostgreSQL outages** stop new dispatches, refresh, session discovery and durable revocation. Recovery reconciles uncertain charges and late reports. Never hold SQL transactions across provider I/O.
- **Caching** starts with bounded health and latency windows. No completion, prompt, credential or permission caching. Future catalog caches must be tenant and configuration version scoped, invalidated on mutation and bounded by TTL. Sampling and provider drift make replay semantics unreliable.

## Metered simulator dispatch

[Admission](../apps/backend/app/api/inference.py) checks key restrictions and selects a synthetic price for ordering. [Dispatch](../apps/backend/app/gateway.py) validates the chosen model again. [Reservation](../apps/backend/app/usage/ledger.py) pins the effective price and month and acquires two holds. [Atomic admission](../apps/backend/app/usage/quotas.py) uses one tenant hash slot and one attempt receipt. A committed intent precedes I/O. No SQL connection stays checked out during the simulator response.

A rejected quota closes unsent work at zero. A terminal simulator report releases both holds and posts actual usage. Without evidence the conservative hold remains pending until the lease elapses. The reconciliation path commits PostgreSQL first and then attempts Redis. If the reply to Redis is lost, the absolute target can be sent again. A higher revision arriving first makes an older delivery harmless. Redis loss can reset quota state. Replaced or expired generations receive no transfer. A hard monthly limit still uses PostgreSQL after cache recovery.

The bounded scanner runs every minute. It can skip another worker's locked request. Configurable quota policies and collection of synthetic prices are active. Live traffic, dashboards, payouts, customer invoicing and crash-proof process telemetry are outside this milestone.

## Quality targets and boundaries

Guarantee bounded request size, streaming buffers, concurrency and work per request. Use explicit pool limits and backpressure. Define separate health and readiness probes, drain on shutdown, and test with two workers. Record p50/p95 and throughput against a controlled mock before setting numerical service objectives. No availability or latency claim exists yet.

Use keyboard-accessible layouts on mobile and desktop, both themes, readable focus, labeled controls, confirmations, loading, empty and failure states. Budget warnings and degraded health must be understandable without color. Test these in the [verification plan](TESTING_STRATEGY.md). See the [API](API_SPECIFICATION.md) and [threat model](SECURITY.md) for trust boundaries and failure contracts.
