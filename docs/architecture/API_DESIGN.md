# API Design

## 1. Principles

* **API-first**: FastAPI generates OpenAPI 3.1; the spec is versioned in the repo and is the contract for the frontend (generated TS client) and future public API.
* REST over HTTPS, JSON (UTF-8), resource-oriented; commands that are not CRUD are explicit sub-resources (`POST /campaigns/{id}/publish`).
* Base path `/v1`. Breaking changes → `/v2` (rare); additive changes within v1. Deprecations announced via `Deprecation`/`Sunset` headers.
* Tenant scope explicit in the path: `/v1/organizations/{org_id}/…`. Client-owned resources nested under `/clients/{client_id}` for creation and listing; direct access by id also nested (`/v1/organizations/{org_id}/campaigns/{campaign_id}`) because ids are globally unique and client scope is checked server-side.

## 2. Conventions

| Topic | Convention |
|---|---|
| IDs | UUIDv7 strings |
| Field naming | `snake_case` JSON |
| Timestamps | RFC 3339 UTC (`2026-11-30T09:00:00Z`); report dates as `YYYY-MM-DD` with explicit `timezone` field |
| Money | `{"amount_micros": "125000000", "currency": "EUR"}` — micros as **string** to avoid JS number precision loss (> 2⁵³); frontend uses a `Money` helper with BigInt |
| Pagination | Cursor-based: `?limit=50&cursor=…` → `{"data": [...], "next_cursor": "…"}`; max limit 200 |
| Filtering/sorting | Explicit allow-listed params (`status=ACTIVE&provider=meta_ads&sort=-created_at`) |
| Partial responses | `?expand=ad_groups,ads` for nested trees (allow-listed) |
| Concurrency | `ETag` = `row_version`; mutating requests on mutable aggregates require `If-Match` → 412 on mismatch |
| Idempotency | `Idempotency-Key` header **required** on POST commands with side effects (publish, start workflow, kill switch, approval decisions, invitations); stored 24 h per (org, user, key, route) with request hash; replay returns the original response; same key + different body → 422 |
| Async commands | Return `202 Accepted` with `{"workflow_run_id": …}` and `Location` header; progress via SSE or polling `GET /workflow-runs/{id}` |
| Errors | RFC 9457 `application/problem+json` |
| Rate limits | `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` headers; 429 with `Retry-After` |
| Localization | `Accept-Language` for messages; data language fields explicit |
| Auth | `Authorization: Bearer <access_token>` (from BFF); no API keys in MVP (public API post-MVP with org-scoped API keys/OAuth client credentials) |

### Error format

```json
{
  "type": "https://docs.kampely.example/problems/invalid-state-transition",
  "title": "Invalid state transition",
  "status": 409,
  "detail": "Campaign must be APPROVED to publish; current status is PENDING_APPROVAL.",
  "instance": "/v1/organizations/…/campaigns/…/publish",
  "code": "campaign.invalid_transition",
  "request_id": "01JF…",
  "errors": [{"field": "budget.amount_micros", "code": "exceeds_client_cap", "message": "…"}]
}
```

Status code policy: 400 malformed, 401 unauthenticated, 403 authenticated but lacking permission **within a resource the user can see**, 404 not found **or not visible** (cross-tenant), 409 state conflict, 412 precondition (ETag), 422 validation, 429 rate/entitlement-rate, 402 plan entitlement exceeded (`code: entitlement.exceeded`), 503 dependency unavailable.

## 3. Endpoint map (MVP)

Prefix `/v1/organizations/{org_id}` omitted after the first group.

### Identity & tenancy
| Method | Path | Permission |
|---|---|---|
| GET | `/v1/me` | authenticated |
| GET | `/v1/me/organizations` | authenticated |
| POST | `/v1/organizations` | authenticated (creates org, caller becomes owner; trial plan) |
| GET/PATCH | `/v1/organizations/{org_id}` | `org.manage` (PATCH) |
| GET | `/members` · POST `/invitations` · DELETE `/members/{user_id}` · PATCH `/members/{user_id}` | `org.member.read` / `org.member.manage` |
| POST | `/v1/invitations/{token}/accept` | authenticated |

### Clients & access
| Method | Path | Permission |
|---|---|---|
| GET/POST | `/clients` | `client.read` (filtered) / `client.create` |
| GET/PATCH/DELETE | `/clients/{client_id}` | `client.read` / `client.update` / `client.archive` |
| GET/POST/DELETE | `/clients/{client_id}/members` | `client.access.manage` |

### Client intelligence, strategy, creatives
| Method | Path | Permission |
|---|---|---|
| POST | `/clients/{id}/business-analysis` → 202 workflow | `client_intel.run_analysis` |
| GET | `/clients/{id}/business-profile` (+ `/versions`) | `client_intel.read` |
| POST | `/clients/{id}/business-profile/versions` | `client_intel.edit` |
| GET/POST | `/clients/{id}/brand-profile` (+ versions) | `client_intel.*` |
| POST | `/clients/{id}/knowledge-sources` · `/upload-url` | `client_intel.edit` |
| GET/POST | `/clients/{id}/strategies` · POST `/strategies/{id}/versions` · POST `/strategies/{id}/accept` | `strategy.*` |
| POST | `/clients/{id}/strategy-proposals` → 202 workflow | `strategy.edit` |
| GET/POST | `/clients/{id}/creatives` · POST `/creatives/{id}/versions` | `creative.*` |
| POST | `/clients/{id}/creative-generations` → 202 workflow | `creative.generate` |
| POST | `/clients/{id}/assets/upload-url` · POST `/assets/{id}/finalize` · GET `/assets/{id}/download-url` | `creative.edit` / `creative.read` |

### Integrations
| Method | Path | Permission |
|---|---|---|
| GET | `/integrations` | `integration.read` |
| POST | `/integrations/{provider}/connect` → `{authorize_url}` | `integration.manage` + step-up |
| GET | `/v1/integrations/oauth/callback/{provider}` (top-level; org from state) | session user = state user |
| DELETE | `/integrations/{id}` | `integration.manage` |
| GET | `/ad-accounts` · PATCH `/ad-accounts/{id}` `{client_id}` | `integration.read` / `ad_account.assign` |
| POST | `/integrations/{id}/health-check` | `integration.manage` |

### Campaigns & approvals
| Method | Path | Permission |
|---|---|---|
| GET/POST | `/clients/{id}/campaigns` | `campaign.read` / `campaign.create` |
| POST | `/clients/{id}/campaign-drafts` → 202 workflow (AI-assisted) | `campaign.create` |
| GET | `/campaigns/{id}?expand=…` | `campaign.read` |
| POST | `/campaigns/{id}/versions` (patch → new version) | `campaign.edit` |
| GET | `/campaigns/{id}/versions/{n}` · `/versions/{n}/diff?against=m` | `campaign.read` |
| POST | `/campaigns/{id}/versions/{n}/submit` | `campaign.submit` |
| POST | `/campaigns/{id}/publish` `{version, expected_content_hash}` (Idempotency-Key) → 202 | `campaign.publish` |
| POST | `/campaigns/{id}/pause` · `/resume` · `/archive` | `campaign.pause` / `campaign.publish` / `campaign.archive` |
| GET | `/approvals?status=pending&mine=true` | approver perms |
| GET | `/approvals/{id}` (snapshot + diff) | subject read perm |
| POST | `/approvals/{id}/decisions` `{decision, content_hash, comment}` (Idempotency-Key, step-up optional) | `campaign.approve` / `optimization.approve` |

### Performance, optimization, reporting
| Method | Path | Permission |
|---|---|---|
| GET | `/clients/{id}/performance?from&to&level&grain&group_by` | `performance.read` |
| GET | `/campaigns/{id}/performance` | `performance.read` |
| POST | `/ad-accounts/{id}/sync` → 202 | `integration.manage` |
| GET/POST/PATCH | `/clients/{id}/optimization-policies` | `optimization.read` / `optimization.policy.manage` |
| GET | `/clients/{id}/optimization-actions?status=` | `optimization.read` |
| POST | `/clients/{id}/optimization-runs` → 202 | `optimization.policy.manage` |
| POST | `/kill-switches` `{scope, scope_id, engaged, reason, pause_live}` | `optimization.kill_switch` (scope-dependent) |
| GET/POST | `/clients/{id}/report-definitions` · POST `/reports` → 202 · GET `/reports/{id}/download-url` · POST `/reports/{id}/share` | `report.*` |

### Workflows, agents, notifications, audit, billing
| Method | Path | Permission |
|---|---|---|
| GET | `/workflow-runs?subject=…` · `/workflow-runs/{id}` (steps, agent runs) | read perm of subject |
| POST | `/workflow-runs/{id}/cancel` · `/pause` · `/resume` · `/steps/{key}/retry` | start permission |
| GET | `/events/stream` (SSE; filtered by permissions) | authenticated member |
| GET | `/agent-runs/{id}` (redacted I/O, tool calls, usage) | read perm of subject |
| GET/PATCH | `/notifications` · `/notification-preferences` | self |
| GET | `/audit-logs?resource=…&from=…` · POST `/audit-logs/exports` | `audit.read` |
| GET | `/billing/subscription` · `/billing/usage` · `/billing/invoices` | `billing.read` |
| POST | `/billing/checkout-session` · `/billing/portal-session` | `billing.manage` |
| POST | `/v1/webhooks/billing` (signature-verified; no session) | — |

### Health
`GET /healthz` (liveness), `GET /readyz` (DB + Redis reachable, migrations at head).

## 4. Realtime

SSE endpoint multiplexes events (`workflow.step_updated`, `agent.token` for streaming generations, `campaign.status_changed`, `notification.created`). Each event is permission-filtered server-side before emission. The BFF proxies SSE; reconnect with `Last-Event-ID` replays from a 10-minute Redis stream buffer.

## 5. OpenAPI and client generation

* Pydantic models are the single source of truth → OpenAPI → `packages/api-client` generated in CI (`openapi-typescript` types + a typed fetch client; Zod schemas generated for runtime validation of critical responses).
* CI fails if the committed OpenAPI differs from generated (contract drift) or if a breaking change is introduced without a version bump (oasdiff).

## 6. Public API (post-MVP)

Same resources, org-scoped API keys (hashed, prefixed `adp_live_…`, scoped permissions, IP allow-lists) or OAuth client credentials for enterprise; separate rate limits; webhooks for outbound events (signed, retried).
