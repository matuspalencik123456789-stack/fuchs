# Backend Architecture

## 1. Style

* **Modular monolith** (ADR-0001): one Python package `adpilot`, one deployable image, two process roles (`api`, `worker`; periodic tasks run inside workers — spike Q-04).
* **Module = bounded context slice** with its own models, services, schemas, events and permissions. Modules own their tables; no other module writes them.
* **Layering inside each module**:
  `api.py` (FastAPI router, HTTP only) → `service.py` (use cases, transactions, authz checks) → `repository.py` (SQLAlchemy queries) → `models.py` (ORM). Pure domain logic (state machines, validators, mappers) in `domain/` with no I/O so it is unit-testable.
* **Public interface**: each module exposes `public.py` (facade functions + DTOs) and `events.py` (event schemas). Other modules may import only these. Enforced with `import-linter` in CI.
* **Strong typing**: `mypy --strict` (or pyright strict), Pydantic v2 for every boundary (HTTP, events, jobs, agent I/O, provider DTOs).

## 2. Module consolidation decisions

The 24 proposed modules were consolidated where separate modules would only create chatty interfaces or circularity.

| Proposed | Final module | Reason |
|---|---|---|
| auth, users | `identity` | Users exist only as authenticated principals; IdP linkage + profile + sessions belong together |
| organizations, memberships | `tenancy` | Membership has no meaning outside an org; org lifecycle and membership invitations are one aggregate |
| permissions | `access` | Role/permission catalogue and the policy decision point are a cross-cutting service used by all modules; separate from tenancy to keep it dependency-free |
| security | `core.security` (infrastructure, not a domain module) | Encryption, KMS, hashing, SSRF-safe fetch are technical capabilities, not a business domain |
| clients | `clients` | |
| business_analysis, brand_profiles | `client_intel` | Both are versioned knowledge about a client produced/curated together; one owner prevents split-brain |
| marketing_strategy | `strategy` | |
| creatives | `creatives` | |
| campaigns | `campaigns` | Includes normalized campaign model, versions, state machine, publish planning |
| approvals | `approvals` | Generic: approves any *approvable subject* (campaign version, optimization action, report) by hash — no import of campaigns |
| integrations | `integrations` | Connections, encrypted credentials, ad account discovery and assignment |
| google_ads, meta_ads, tiktok_ads | `providers.ads.google_ads`, `.meta_ads`, `.tiktok_ads` (adapters, not domain modules) | They are anti-corruption adapters behind one port; no business rules live there |
| — (new) | `ad_operations` | Single gateway for every external mutation; owns the intent ledger (ADR-0009). Split out so campaigns and optimization both use it without depending on each other |
| performance | `performance` | |
| optimization | `optimization` | Includes the deterministic guardrail engine |
| reporting | `reporting` | |
| billing | `billing` | |
| agents | `agents` + `model_router` | Agent definitions/runs vs model access are separate concerns; router is reused by non-agent code (e.g., embeddings) |
| workflows | `workflows` | |
| notifications | `notifications` | |
| audit | `audit` | |

Final list: **identity, tenancy, access, clients, client_intel, strategy, creatives, campaigns, approvals, integrations, ad_operations, performance, optimization, reporting, billing, agents, model_router, workflows, notifications, audit** + `core` + `providers`.

## 3. Dependency graph (allowed imports of `public.py`)

```mermaid
flowchart BT
  core[core]
  audit --> core
  access --> core
  identity --> core
  tenancy --> identity & access & audit
  notifications --> tenancy
  billing --> tenancy
  clients --> tenancy & access & audit & billing
  model_router --> core & billing
  agents --> model_router
  client_intel --> clients
  strategy --> client_intel
  creatives --> client_intel
  approvals --> access & audit & clients
  integrations --> clients
  ad_operations --> integrations
  campaigns --> strategy & creatives & approvals & ad_operations & integrations
  performance --> integrations & campaigns
  optimization --> performance & campaigns & approvals & ad_operations
  reporting --> performance & campaigns & clients
  workflows --> agents & campaigns & creatives & strategy & client_intel & optimization & reporting & performance
```

Rules:
* **Acyclic.** `workflows` is the top orchestration layer; domain modules never import `workflows` or `agents`. They react to each other through events.
* `agents` never imports domain modules. Agent **tools** are defined in `workflows/tools/` and call domain `public.py` facades with the run's tenant context — so the dependency arrow is workflows → domain, never agents → domain.
* `approvals` knows only `(subject_type, subject_id, subject_version, content_hash)`; subject owners register a `SubjectResolver` at startup (dependency inversion, no import cycle).
* `billing` is a leaf provider of entitlements; modules call `billing.public.check_entitlement()`.

## 4. Module specifications

Notation: **Owns** = tables; **Emits/Consumes** = domain events (`<module>.<event>`); **Perms** = permission keys checked (see §5).

### identity
* **Responsibilities**: map IdP identities to `users`; profile; user preferences (locale, timezone); session revocation list; API personal tokens (post-MVP).
* **Owns**: `users`, `user_identities`.
* **Services**: `resolve_principal(jwt_claims) -> Principal`, `get_user`, `update_profile`, `deactivate_user`.
* **Public**: `Principal`, `get_user(user_id)`.
* **Depends**: core.
* **Emits**: `identity.user_created`, `identity.user_deactivated`. **Consumes**: none.
* **Perms**: self-service only; `org.member.manage` for deactivation in org scope.

### tenancy
* **Responsibilities**: organization lifecycle (create, settings, suspend, delete with grace period), memberships, invitations, teams (post-MVP), org settings (timezone, default currency, data region, SoD policy).
* **Owns**: `organizations`, `memberships`, `invitations`.
* **Services**: `create_organization`, `invite_member`, `accept_invitation`, `change_member_role`, `remove_member`, `get_org_context`.
* **Public**: `OrgContext`, `list_memberships(user_id)`.
* **Emits**: `tenancy.org_created`, `tenancy.member_added|removed|role_changed`, `tenancy.org_suspended`.
* **Consumes**: `billing.subscription_status_changed` (suspend on non-payment after grace).
* **Perms**: `org.manage`, `org.member.manage`, `org.member.read`.

### access
* **Responsibilities**: permission catalogue (code-defined), system roles, custom roles (post-MVP), **policy decision point** `authorize(principal, action, resource)` combining org role + client membership + resource state.
* **Owns**: `roles`, `role_permissions`, `client_memberships` (*client-level grants*).
* **Services**: `authorize`, `effective_permissions(principal, org, client?)`, `grant_client_access`, `revoke_client_access`.
* **Public**: `require(principal, perm, scope)` FastAPI dependency; `PermissionDenied`.
* **Emits**: `access.client_access_granted|revoked`.
* **Perms**: `client.access.manage`.

### clients
* **Responsibilities**: agency's customers: legal name, website, industry, markets, currency, timezone, spending caps, contacts, lifecycle (active/paused/archived).
* **Owns**: `clients`, `client_spend_caps` (columns on clients in MVP).
* **Services**: CRUD, `archive_client`, `get_client_context`.
* **Emits**: `clients.created|updated|archived`.
* **Consumes**: none.
* **Perms**: `client.create`, `client.read`, `client.update`, `client.archive`.
* **Entitlements**: client count limit.

### client_intel
* **Responsibilities**: business analysis results (offer, USPs, audiences, competitors, seasonality) and brand profile (voice, colours, logos, do/don't list), both **versioned**; source documents and crawled pages metadata.
* **Owns**: `business_profiles` (versioned), `brand_profiles` (versioned), `knowledge_sources`.
* **Services**: `start_business_analysis` (via workflow), `save_business_profile_version`, `save_brand_profile_version`, `get_current_profile`.
* **Emits**: `client_intel.business_profile_versioned`, `client_intel.brand_profile_versioned`.
* **Perms**: `client_intel.read`, `client_intel.edit`, `client_intel.run_analysis`.

### strategy
* **Responsibilities**: marketing strategies per client: goals, KPIs, channel mix, budget allocation (micros), audiences, messaging pillars, timeline; versioned; status (draft/accepted/archived).
* **Owns**: `marketing_strategies`, `strategy_versions`.
* **Emits**: `strategy.version_created`, `strategy.accepted`.
* **Perms**: `strategy.read`, `strategy.edit`, `strategy.accept`.

### creatives
* **Responsibilities**: creative concepts, immutable creative versions (headline/body/CTA/asset refs per format), asset upload & validation pipeline, AI generation requests, platform format checks.
* **Owns**: `creatives`, `creative_versions`, `creative_assets`.
* **Services**: `request_upload_url` (pre-signed PUT), `finalize_asset` (scan, probe, thumbnail), `create_version`, `check_format(version, platform)`.
* **Emits**: `creatives.version_created`, `creatives.asset_ready`, `creatives.asset_rejected`.
* **Consumes**: none.
* **Perms**: `creative.read`, `creative.edit`, `creative.generate`.
* **Entitlements**: storage GB, AI generation credits.

### campaigns
* **Responsibilities**: normalized campaign aggregate (campaign → ad groups → ads), immutable versions with content hash, state machine ([CAMPAIGN_LIFECYCLE.md](CAMPAIGN_LIFECYCLE.md)), validation (schema, platform capability, client caps), publish planning, external id mapping, status sync application.
* **Owns**: `campaigns`, `campaign_versions`, `ad_groups`, `ads` (live mirror), `external_entity_refs`.
* **Services**: `create_draft`, `edit_draft` (→ new version), `validate`, `submit_for_approval`, `plan_publish`, `apply_publish_result`, `pause`, `resume`, `complete`, `archive`.
* **Public**: `get_campaign_tree`, `resolve_external_ref(provider, external_id)`.
* **Emits**: `campaigns.version_created`, `campaigns.status_changed`, `campaigns.published`, `campaigns.publish_failed`.
* **Consumes**: `approvals.granted|rejected` (subject_type=campaign_version), `ad_operations.operation_completed`, `performance.status_drift_detected`.
* **Perms**: `campaign.read`, `campaign.create`, `campaign.edit`, `campaign.submit`, `campaign.publish`, `campaign.pause`, `campaign.archive`.

### approvals
* **Responsibilities**: approval requests bound to subject+version+hash, approval policies (number/kind of approvers, SoD), decisions (append-only), expiry, supersession.
* **Owns**: `approval_requests`, `approval_decisions`, `approval_policies`.
* **Services**: `request_approval`, `decide`, `supersede(subject)`, `is_approved(subject, version, hash)`.
* **Emits**: `approvals.requested`, `approvals.granted`, `approvals.rejected`, `approvals.superseded`, `approvals.expired`.
* **Consumes**: `campaigns.version_created` → supersede; `optimization.action_invalidated` → supersede.
* **Perms**: subject-specific: `campaign.approve`, `optimization.approve`, `report.approve`.

### integrations
* **Responsibilities**: provider connections per org, encrypted credential storage + refresh, OAuth state, ad account discovery, account → client assignment, health checks, scope/permission introspection, disconnect/revoke.
* **Owns**: `integrations`, `integration_credentials`, `oauth_states`, `ad_accounts`.
* **Services**: `begin_connect`, `complete_connect`, `discover_accounts`, `assign_account(client)`, `get_authorized_client(org, ad_account)` (used by gateway), `with_credentials(integration) -> ProviderSession` (internal only; never serialised).
* **Emits**: `integrations.connected`, `integrations.degraded`, `integrations.revoked`, `integrations.account_assigned`.
* **Consumes**: `clients.archived` (unassign accounts).
* **Perms**: `integration.manage`, `integration.read`, `ad_account.assign`.

### ad_operations
* **Responsibilities**: **the only code path that mutates ad platforms**. Intent ledger, idempotency keys, per-account serialization, execution, retry policy, reconciliation of UNKNOWN outcomes, read-back verification, kill switch enforcement.
* **Owns**: `ad_operations`, `ad_operation_attempts`, `kill_switches`.
* **Services**: `submit_plan(ops[]) -> plan_id`, `execute(op_id)` (worker), `reconcile(op_id)`, `engage_kill_switch(scope)`.
* **Emits**: `ad_operations.operation_completed|failed|unknown`, `ad_operations.kill_switch_engaged`.
* **Consumes**: none (called directly by campaigns/optimization).
* **Perms**: caller must pass an `AuthorizationProof` (approval id + hash, or guardrail decision id). The gateway verifies the proof itself; it does not trust callers.

### performance
* **Responsibilities**: scheduled sync of metrics and entity statuses, normalisation, storage (partitioned), restatement windows, conversion action catalogue, data freshness tracking, drift detection (platform-side edits).
* **Owns**: `performance_metrics_daily` (partitioned), `conversion_actions`, `sync_cursors`, `sync_runs`.
* **Emits**: `performance.synced`, `performance.status_drift_detected`, `performance.anomaly_detected`.
* **Perms**: `performance.read`; sync triggers `integration.manage`.

### optimization
* **Responsibilities**: optimization policies (mode, limits, allowed actions), evaluation runs, proposed actions, deterministic guardrail engine, execution via gateway, outcome measurement.
* **Owns**: `optimization_policies`, `optimization_runs`, `optimization_actions`.
* **Emits**: `optimization.action_proposed`, `optimization.action_executed`, `optimization.action_denied`.
* **Consumes**: `performance.synced` (trigger evaluation if due), `approvals.granted` (subject_type=optimization_action).
* **Perms**: `optimization.read`, `optimization.policy.manage`, `optimization.approve`, `optimization.kill_switch`.

### reporting
* **Responsibilities**: report templates, scheduled/ad-hoc report generation, AI narrative, PDF/CSV export, shareable links (signed, expiring).
* **Owns**: `report_definitions`, `reports`.
* **Emits**: `reporting.report_ready`. **Consumes**: `performance.synced` (for scheduled reports).
* **Perms**: `report.read`, `report.create`, `report.share`.

### billing
* **Responsibilities**: plans, entitlements, subscription mirror, invoices mirror, usage metering (AI credits, clients, seats), provider webhooks.
* **Owns**: `plans`, `subscriptions`, `invoices`, `usage_records`, `entitlement_overrides`.
* **Public**: `check_entitlement(org, feature, quantity)`, `record_usage(org, meter, qty, idempotency_key)`.
* **Emits**: `billing.subscription_status_changed`, `billing.limit_reached`.
* **Perms**: `billing.manage`, `billing.read`.

### agents
* **Responsibilities**: agent definitions (prompt templates versioned, I/O schemas, allowed tools, model task class), ADK runtime adapter, agent run persistence (inputs/outputs/trace refs), evaluation harness.
* **Owns**: `agent_definitions`, `agent_runs`, `agent_run_events`.
* **Public**: `run_agent(definition_key, input, ctx: AgentContext, tools: ToolSet) -> AgentResult`.
* **Emits**: `agents.run_completed|failed`.
* **Perms**: none directly — the invoking workflow is authorised.

### model_router
* **Responsibilities**: model registry, task-based routing, provider clients, token/cost accounting, fallbacks, timeouts, tenant budgets. See [AI_MODEL_ROUTING.md](AI_MODEL_ROUTING.md).
* **Owns**: `model_registry` (config), `llm_calls` (usage ledger, partitioned).
* **Public**: `complete(task, messages, schema?, ctx)`, `embed(...)`.

### workflows
* **Responsibilities**: durable workflow definitions (business analysis, strategy, creative generation, campaign draft, publish, optimization cycle, report), step persistence, pause/resume/cancel, retries, human-wait steps, agent tool sets.
* **Owns**: `workflow_runs`, `workflow_steps`.
* **Emits**: `workflows.run_status_changed`.
* **Consumes**: many (triggers).
* **Perms**: start = permission of the use case (e.g., `client_intel.run_analysis`); cancel = same or `org.manage`.

### notifications
* **Responsibilities**: in-app notifications, email, (post-MVP Slack/webhooks), per-user preferences, digesting.
* **Owns**: `notifications`, `notification_preferences`.
* **Consumes**: approvals.*, campaigns.publish_failed, integrations.degraded, optimization.action_*, billing.limit_reached, reporting.report_ready.

### audit
* **Responsibilities**: append-only audit log of security, permission, approval, financial and integration events; tamper-evidence (hash chain per org); export.
* **Owns**: `audit_logs` (partitioned, INSERT-only grant).
* **Public**: `record(actor, action, resource, before?, after?, ctx)` — called inside the same DB transaction as the action.
* **Perms**: `audit.read`.

## 5. Permission catalogue (MVP)

Permissions are code-defined constants; roles map to permission sets. Scope = org or client.

| Role (scope) | Intended for | Key permissions |
|---|---|---|
| `org_owner` (org) | Agency owner | all, incl. `billing.manage`, `org.manage` |
| `org_admin` (org) | Ops lead | all except ownership transfer/org deletion |
| `org_member` (org) | Staff; client access via client memberships | `client.read` only for assigned clients |
| `org_billing` (org) | Finance | `billing.*`, `report.read` |
| `client_manager` (client) | Account lead | everything in client incl. `campaign.publish`, `campaign.approve`, `optimization.policy.manage` |
| `client_editor` (client) | Strategist / media buyer | create/edit intel, strategy, creatives, campaigns; `campaign.submit`; **no** approve/publish by default |
| `client_viewer` (client) | Analyst | read + reports |
| `client_approver` (client) | External client stakeholder | `campaign.read`, `campaign.approve`, `report.read` only |

Authorization decision = `org_role_perms ∪ client_role_perms(client)` intersected with **resource state rules** (e.g., cannot edit an ARCHIVED campaign) and **plan entitlements**. Decisions are evaluated server-side in `access.authorize`; the frontend only receives the effective permission set for UI hints.

## 6. Domain events

* Schema: Pydantic model with `event_id (uuidv7)`, `event_type`, `occurred_at`, `organization_id`, `actor` (user/system/agent), `payload`, `schema_version`.
* Delivery: written to the job queue inside the producing transaction → at-least-once delivery to handlers; handlers MUST be idempotent (dedupe on `event_id` via `processed_events` table per handler where side effects are not naturally idempotent).
* No external event bus in MVP (ADR-0018).

## 7. Error model

* Domain errors are typed exceptions (`NotFound`, `PermissionDenied`, `InvalidStateTransition`, `ValidationFailed`, `EntitlementExceeded`, `ConflictVersion`, `ProviderError(kind, retryable)`), mapped to RFC 9457 problem responses ([API_DESIGN.md](API_DESIGN.md)).
* Cross-tenant lookups return **404**, never 403, to avoid existence disclosure.

## 8. Repository structure proposal

```
adpilot/
├── backend/
│   ├── pyproject.toml            # uv-managed; ruff, mypy, pytest, import-linter
│   ├── alembic/                  # migrations (role: adpilot_migrator)
│   ├── src/adpilot/
│   │   ├── main_api.py           # FastAPI app factory
│   │   ├── main_worker.py        # Procrastinate worker entry
│   │   ├── core/                 # config, db (engine, tenant session), events, jobs,
│   │   │                         # security (crypto, kms, ssrf_fetch), storage, ratelimit, telemetry
│   │   ├── modules/
│   │   │   ├── identity/ tenancy/ access/ clients/ client_intel/ strategy/
│   │   │   ├── creatives/ campaigns/ approvals/ integrations/ ad_operations/
│   │   │   ├── performance/ optimization/ reporting/ billing/ notifications/ audit/
│   │   │   │   └── <module>/{api.py, public.py, service.py, repository.py, models.py,
│   │   │   │                schemas.py, events.py, permissions.py, domain/}
│   │   ├── providers/ads/{base.py, capabilities.py, google_ads/, meta_ads/, tiktok_ads/, mock/}
│   │   ├── ai/{model_router/, agents/, runtime_adk/, prompts/, evals/}
│   │   └── workflows/{engine/, definitions/, tools/}
│   └── tests/{unit, integration, tenant_isolation, contract, e2e}
├── frontend/                     # Next.js app (see FRONTEND_ARCHITECTURE.md)
├── packages/api-client/          # generated TS client + zod (from OpenAPI)
├── infra/
│   ├── docker/                   # Dockerfiles
│   ├── compose/                  # docker-compose.yml, keycloak realm, minio init
│   └── terraform/                # cloud infrastructure (post-M0)
├── docs/architecture/            # this documentation
└── .github/workflows/            # CI/CD
```
