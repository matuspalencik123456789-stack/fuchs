# System Components and Communication

## 1. Diagram index

| Required diagram | Location |
|---|---|
| High-level system architecture | [SYSTEM_OVERVIEW.md §3](SYSTEM_OVERVIEW.md#3-high-level-architecture) |
| Application component architecture | §3 below |
| Authentication flow | §4.1 |
| Advertising OAuth connection flow | §4.2 |
| AI agent orchestration | [AI_AGENT_ARCHITECTURE.md §3](AI_AGENT_ARCHITECTURE.md#3-orchestration-model) |
| Campaign creation workflow | §4.3 |
| Campaign approval workflow | §4.4 |
| Campaign publishing workflow | §4.5 |
| Performance data synchronisation | §4.6 |
| Optimisation execution workflow | §4.7 |
| Campaign state machine | [CAMPAIGN_LIFECYCLE.md](CAMPAIGN_LIFECYCLE.md) |
| ER diagram | [DATABASE_ERD.md](DATABASE_ERD.md) |

## 2. Runtime components

| Component | Process | Responsibilities | Talks to | Scaling |
|---|---|---|---|---|
| **web** | Next.js server (Node 22 LTS) | SSR UI, OIDC login (BFF), session cookie, proxy `/api/*` to backend with bearer token, SSE relay | IdP, api | Horizontal, stateless (sessions in Redis) |
| **api** | Uvicorn + FastAPI | REST `/v1`, authn (JWT validation), authz, validation, synchronous domain commands, transactional job enqueue, OAuth callbacks for ad platforms, billing webhooks | Postgres, Redis, S3, IdP JWKS, ad platforms (OAuth code exchange only; all other provider calls run in workers), billing | Horizontal, stateless |
| **worker** | Procrastinate worker (asyncio) running the same codebase | Workflow steps, AI agent runs, ad operations, sync jobs, reports, notifications | Postgres, Redis, S3, model providers, ad platforms, email | Horizontal; separate queues/pools (see below) |
| **scheduler** | *Not a separate process* (M0 finding, spike Q-04): every Procrastinate worker runs the periodic deferrer and the DB de-duplicates deferrals | Emits periodic jobs (sync, optimisation evaluation, health checks, retention, stalled-job recovery) | Postgres | n/a |
| **migrator** | One-shot container | Alembic migrations with privileged DB role | Postgres | Run per deploy |
| **postgres** | Managed PostgreSQL | System of record, RLS, job queue tables, workflow state | — | Vertical + read replica later |
| **redis** | Managed Redis/Valkey | Token-bucket rate limiting per provider/account, short-lived cache, SSE pub/sub fan-out, BFF session store | — | Single primary + replica |
| **object storage** | S3 / MinIO | Creative assets, report PDFs, raw provider payload snapshots, exports | — | Managed |
| **otel-collector** | OpenTelemetry Collector | Receive OTLP, scrub PII attributes, export to backend | Observability backend | 2 replicas |

### Worker queues

| Queue | Work | Concurrency rationale |
|---|---|---|
| `interactive` | Short user-triggered jobs (validation, small agent calls) | Low latency; small timeouts |
| `ai` | Long agent runs, creative generation | Bounded by model-provider rate limits and cost |
| `ad_ops` | All ad platform **mutations** | Serialised per ad account via Procrastinate `lock` = `adacct:{id}` |
| `sync` | Performance/status synchronisation (reads) | Rate-limited per provider account by Redis token buckets |
| `default` | Reports, notifications, housekeeping | |

## 3. Application component architecture

```mermaid
flowchart TB
  subgraph web["web (Next.js)"]
    UI["App Router pages<br/>(feature modules)"]
    BFF["BFF route handlers<br/>/api/* proxy, /auth/*"]
    SESS["Session store client"]
  end

  subgraph api["Backend (shared codebase, api + worker processes)"]
    direction TB
    HTTP["HTTP layer<br/>routers, deps, error mapping"]
    CTX["Request context<br/>principal · org · tenant DB session"]
    subgraph domain["Domain modules"]
      direction LR
      IDN[identity] --- TEN[tenancy] --- ACC[access]
      CLI[clients] --- INT[client_intel]
      STR[strategy] --- CRE[creatives] --- CMP[campaigns]
      APR[approvals] --- PUB[ad_operations]
      ING[integrations] --- PRF[performance]
      OPT[optimization] --- REP[reporting]
      BIL[billing] --- NOT[notifications] --- AUD[audit]
    end
    WF["workflows<br/>(durable step engine)"]
    AI["agents<br/>(ADK runtime + agent defs)"]
    MR["model_router"]
    PRV["providers.ads<br/>GoogleAds · Meta · TikTok · Mock"]
    CORE["core: db, tenancy ctx, events, jobs,<br/>crypto, storage, rate limit, telemetry"]
  end

  UI --> BFF --> HTTP --> CTX --> domain
  domain --> CORE
  WF --> domain
  WF --> AI --> MR
  AI -. "read-only tools<br/>(service facades)" .-> domain
  PUB --> PRV
  PRF --> PRV
  ING --> PRV
```

**Communication rules**

1. **Inbound**: browser → web (cookie session) → api (Bearer access token, server-to-server). No direct browser → api calls in production.
2. **Inside the monolith**: modules call each other only through their `public.py` service facade with typed DTOs (no cross-module ORM model imports; enforced by `import-linter` contracts).
3. **Asynchronous**: a module publishes a **domain event** inside its DB transaction (`core.events.publish`). In-process synchronous subscribers run in the same transaction only for invariants (e.g., invalidate approval on version change); everything else is delivered **after commit** as a Procrastinate job (transactional outbox semantics because the job row is in the same transaction).
4. **External APIs**: only through `providers.ads.*` adapters (ad platforms), `model_router` (LLMs), `billing.provider` (Stripe), `notifications.channels` (email). Each has timeouts, retries, circuit breaker and OTel spans.
5. **Realtime UI**: workers publish progress events to Redis pub/sub channel `org:{org_id}:runs`; api exposes `GET /v1/.../events` as SSE after authz; web relays SSE.

## 4. Cross-cutting flows

### 4.1 Authentication flow (OIDC Authorization Code + PKCE, BFF)

```mermaid
sequenceDiagram
  autonumber
  actor U as User (browser)
  participant W as web (Next.js BFF)
  participant I as OIDC IdP
  participant A as api (FastAPI)
  participant R as Redis (sessions)
  participant P as Postgres

  U->>W: GET /app (no session)
  W->>W: create state, nonce, PKCE verifier (stored in short-lived signed cookie)
  W-->>U: 302 to IdP /authorize (code, PKCE S256, scope=openid profile email offline_access)
  U->>I: authenticate (password+MFA / SSO / passkey)
  I-->>U: 302 /auth/callback?code&state
  U->>W: GET /auth/callback
  W->>I: POST /token (code + verifier, confidential client)
  I-->>W: id_token, access_token (aud=adpilot-api, 5–10 min), refresh_token
  W->>W: validate id_token (iss, aud, nonce, signature)
  W->>R: store session {sub, tokens(encrypted), expiry}
  W-->>U: Set-Cookie __Host-adp_sid (HttpOnly, Secure, SameSite=Lax)
  U->>W: GET /api/v1/me (cookie)
  W->>A: GET /v1/me (Authorization: Bearer access_token)
  A->>A: verify JWT via cached JWKS (iss, aud, exp, alg allow-list)
  A->>P: upsert users by (idp_issuer, idp_subject), load memberships
  A-->>W: user + organizations + effective permissions
  W-->>U: JSON
  Note over W,I: Access token refreshed server-side by BFF using refresh_token (rotation enabled at IdP).
  Note over A: ADPILOT never trusts org/role claims from the IdP, memberships live in ADPILOT DB.
```

### 4.2 Advertising OAuth connection flow (generic; provider specifics in ADVERTISING_INTEGRATIONS.md)

```mermaid
sequenceDiagram
  autonumber
  actor U as Agency admin
  participant W as web
  participant A as api (integrations)
  participant P as Postgres
  participant X as Ad platform OAuth
  participant Q as Job queue
  participant K as KMS

  U->>W: "Connect Google Ads" (org context)
  W->>A: POST /v1/organizations/{org}/integrations/google_ads/connect
  A->>A: authz: integration.manage
  A->>P: insert oauth_states {state(256-bit), org_id, user_id, provider, pkce_verifier_enc, expires_at=+10m}
  A-->>W: {authorize_url}
  W-->>U: redirect to provider consent screen
  U->>X: consent (scopes / assets selection)
  X-->>U: 302 /v1/integrations/oauth/callback/google_ads?code&state
  U->>A: GET callback (top-level navigation, cookie session via BFF)
  A->>P: consume oauth_states (single use, not expired, same user)
  A->>X: exchange code → tokens
  A->>K: generate data key (envelope encryption)
  A->>P: upsert integrations(status=CONNECTED) + integration_credentials(ciphertext, key_id)
  A->>Q: enqueue integration.discover_accounts(org_id, integration_id) [same tx]
  A-->>U: 302 back to web /integrations?connected=google_ads
  Q->>A: worker: list accessible accounts via adapter (read-only)
  A->>P: upsert ad_accounts (status=DISCOVERED)
  Note over U,P: Accounts are unusable until an admin explicitly assigns each ad account to a client (ad_account.client_id) — discovery ≠ authorisation.
```

### 4.3 Campaign creation workflow

```mermaid
sequenceDiagram
  autonumber
  actor U as Strategist
  participant A as api
  participant WF as workflows engine
  participant CA as Campaign Agent (ADK)
  participant CR as Compliance Reviewer
  participant C as campaigns module
  participant P as Postgres

  U->>A: POST /clients/{c}/campaign-drafts {strategy_id, channel, objective, budget}
  A->>A: authz campaign.create on client, entitlement check
  A->>WF: start workflow "campaign_draft" (idempotency key from header)
  WF->>P: workflow_runs + steps persisted, job enqueued
  WF->>CA: step build_draft(input: strategy, brand, creatives refs, platform capabilities)
  CA->>CA: read-only tools: get_strategy, get_brand, list_creatives, get_capabilities
  CA-->>WF: CampaignSpec (validated Pydantic, platform-neutral)
  WF->>C: create campaign + version v1 (status DRAFT) — deterministic code, not agent
  WF->>C: validate(version) — schema + platform rules + guardrails (DRAFT→VALIDATION)
  alt validation errors
    C-->>WF: errors → status DRAFT with issues
  else valid
    WF->>CR: step compliance_review(version snapshot)
    CR-->>WF: findings (deterministic rule results + LLM findings)
    WF->>C: record review, status → PENDING_APPROVAL or back to DRAFT if blocking findings
  end
  WF-->>U: SSE progress + final state
```

### 4.4 Campaign approval workflow

```mermaid
sequenceDiagram
  autonumber
  actor S as Submitter
  actor AP as Approver (agency or client)
  participant A as api
  participant AP2 as approvals module
  participant C as campaigns module
  participant N as notifications

  S->>A: POST /campaigns/{id}/versions/{v}/submit
  A->>C: require status PENDING_APPROVAL-eligible, compliance passed
  C->>AP2: create approval_request(subject=campaign_version, content_hash, policy)
  AP2->>N: notify eligible approvers
  AP->>A: GET approval (renders immutable snapshot + diff vs last approved)
  AP->>A: POST /approvals/{id}/decisions {decision: APPROVE, content_hash, comment}
  A->>AP2: authz campaign.approve on client, SoD check (approver ≠ author if policy), hash matches current version
  AP2->>AP2: record decision (append-only), evaluate policy (e.g., 1 agency + 1 client approval)
  alt policy satisfied
    AP2-->>C: event approval.granted(version, hash)
    C->>C: version status → APPROVED (approved_hash = hash)
  else rejected
    AP2-->>C: event approval.rejected
    C->>C: status → REJECTED
  end
  Note over C: Any material edit creates v+1 and emits campaign.version_created → approvals for older versions become SUPERSEDED.
```

### 4.5 Campaign publishing workflow

```mermaid
sequenceDiagram
  autonumber
  actor U as Media buyer
  participant A as api
  participant C as campaigns
  participant G as spend checks (campaigns.validate + client caps + entitlements)
  participant O as ad_operations gateway
  participant W as worker (ad_ops queue, lock adacct:X)
  participant X as Ad platform

  U->>A: POST /campaigns/{id}/publish {version, Idempotency-Key}
  A->>C: preconditions: status APPROVED, approved_hash == version.hash, user has campaign.publish, ad account assigned to client, integration healthy
  A->>G: spend checks (budget ≤ client caps, plan limits, currency match)
  A->>C: status → PUBLISHING
  A->>O: create publish_plan (ordered ad_operations: create campaign PAUSED → budgets → ad groups → upload assets → creatives → ads → activate) each with deterministic idempotency_key
  O->>W: enqueue execute_plan (same tx)
  loop each operation (ordered, resumable)
    W->>W: re-check preconditions (TOCTOU) + operation status
    alt operation already CONFIRMED
      W->>W: skip
    else status UNKNOWN (previous timeout)
      W->>X: reconcile: search by external reference tag/name
    else PENDING
      W->>W: mark SENT (commit) before calling
      W->>X: mutate
      X-->>W: result / error
      W->>W: CONFIRMED (store external id) or FAILED/UNKNOWN
    end
  end
  alt all confirmed
    W->>C: status → ACTIVE (or SCHEDULED start) , external ids mapped
  else non-retryable failure
    W->>C: status → PUBLISH_FAILED , partial entities left PAUSED, operator notified
  end
```

### 4.6 Performance data synchronisation

```mermaid
sequenceDiagram
  autonumber
  participant S as periodic task in worker
  participant Q as job queue
  participant W as worker (sync)
  participant RL as Redis token bucket
  participant X as Ad platform reporting API
  participant OBJ as Object storage
  participant P as Postgres (performance_metrics_daily partitions)

  S->>Q: every N h: enqueue sync.performance(org, ad_account, window) with queueing_lock per account
  Q->>W: run job (tenant context set from job args)
  W->>RL: acquire tokens (provider, account)
  W->>X: request report (GAQL SearchStream / Insights async job / TikTok report)
  X-->>W: rows (or async job id → poll with backoff)
  W->>OBJ: store raw payload snapshot (gzip, 30–90 d retention)
  W->>W: normalise → metric rows (micros, currency, timezone=account tz)
  W->>P: UPSERT by (ad_account, level, external_id, date, attribution_key) — idempotent
  W->>P: update sync_cursors (last_success, lookback window)
  W->>Q: emit performance.synced(org, account, date_range)
  Note over W,P: Re-sync a trailing lookback window (e.g., 7–28 days) because platforms restate conversions.
```

### 4.7 Optimisation execution workflow

```mermaid
sequenceDiagram
  autonumber
  participant S as periodic task in worker
  participant W as worker
  participant PA as Performance Analyst Agent
  participant OA as Optimization Agent
  participant GE as Guardrail engine (deterministic)
  participant APR as approvals
  participant O as ad_operations gateway
  participant X as Ad platform

  S->>W: optimization.evaluate(org, client, policy) respecting frequency/cooldown
  W->>W: kill-switch check (global, org, client, policy)
  W->>PA: analyse metrics snapshot (read-only)
  PA-->>W: diagnosis (structured)
  W->>OA: propose actions given diagnosis + policy summary
  OA-->>W: ProposedAction[] (structured, with rationale)
  W->>GE: evaluate each action against policy, limits, cooldowns, data sufficiency, budget caps
  GE-->>W: ALLOW / REQUIRE_APPROVAL / DENY (+ reasons), clamped values
  alt mode = RECOMMEND_ONLY or DENY
    W->>W: persist as recommendation only
  else REQUIRE_APPROVAL
    W->>APR: approval_request(subject=optimization_action, hash)
    APR-->>W: later: approval.granted → re-evaluate with GE (state may have changed)
  else ALLOW (controlled automation)
    W->>O: create ad_operation (idempotency key = policy+action+window)
    O->>X: mutate (via ad_ops queue, account lock)
    O->>O: confirm + read-back reconcile
  end
  W->>W: audit every decision, schedule outcome measurement
```
