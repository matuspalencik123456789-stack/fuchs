# Multi-Tenancy Architecture

## 1. Model

```
Organization (agency, tenant boundary)
 ├── Memberships (user ↔ org, org-scope role)
 ├── Clients (agency customers)
 │    ├── Client memberships (user ↔ client, client-scope role)
 │    ├── Ad accounts (assigned from org integrations)
 │    └── intel, strategies, creatives, campaigns, reports, policies…
 └── Integrations (connections to Google/Meta/TikTok, owned by the org)
```

* **Tenant = organization.** Every tenant-owned record has `organization_id`.
* **Users are global** and may belong to several orgs (freelancers, holding groups). The active org is selected per request; it is never inferred.
* **Clients are owned by exactly one org.** If a client moves agencies, the new agency creates its own client record and reconnects ad accounts; no data is transferred between tenants without an explicit export/import.
* **Team access**: org owners/admins see all clients. `org_member` sees **only** clients where they hold a `client_membership`. Teams (groups of users granted to client sets) are post-MVP and will expand into client memberships, not add a new authz path.
* **External client approvers** are users with an org membership of role `org_member` *with no org permissions* plus a `client_approver` client membership. (Alternative "guest" membership type: Q-05.)

## 2. Defence in depth — four enforcement layers

| Layer | Mechanism | Stops |
|---|---|---|
| L1 API | Org in path (`/v1/organizations/{org_id}/…`) + membership check + permission check (`access.authorize`) | Unauthorised users, wrong-org requests |
| L2 Service | Repositories require a `TenantContext`; queries constructed via `TenantScopedRepository` that always filters by `organization_id`; client-scope filter applied for `org_member` | Developer mistakes in query construction |
| L3 Database | **RLS** policies on every tenant table, `FORCE ROW LEVEL SECURITY`, no role with `BYPASSRLS` (platform access via explicit `platform_ops_all` policies, ADR-0019); composite FKs `(organization_id, parent_id)` | Missing filters, raw SQL, ORM bugs, cross-tenant FK linking |
| L4 Verification | Automated tenant isolation test suite + schema lint in CI + runtime anomaly alerts | Regressions |

The frontend never filters for security — it only reflects what the API returns.

## 3. PostgreSQL RLS strategy

### 3.1 Context propagation into the database

Every unit of work opens a transaction and sets **transaction-local** settings:

```sql
BEGIN;
SELECT set_config('app.org_id',   :org_id,   true);   -- true = local to transaction
SELECT set_config('app.user_id',  :user_id,  true);   -- nullable for system jobs
SELECT set_config('app.actor',    :actor,    true);   -- user|system|agent
-- … statements …
COMMIT;
```

`SET LOCAL` semantics (via `is_local=true`) guarantee the setting dies with the transaction — essential with connection pooling (PgBouncer in transaction mode or SQLAlchemy pool). A SQLAlchemy `after_begin` event hook sets these from the Python `contextvars` tenant context; if no context is present, the hook sets `app.org_id` to an impossible value so all RLS-protected queries return zero rows (**fail closed**).

### 3.2 Policies

Generic policy applied by migration helper to every tenant table:

```sql
ALTER TABLE app.campaigns ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.campaigns FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON app.campaigns
  USING      (organization_id = current_setting('app.org_id', true)::uuid)
  WITH CHECK (organization_id = current_setting('app.org_id', true)::uuid);
```

Special cases:
* `roles`: `USING (organization_id IS NULL OR organization_id = current_org())`, write only own org.
* `organizations`: readable where `id = current_org()`; org discovery for a user (`GET /me`) uses a SECURITY DEFINER function `app.orgs_for_user(user_id)` that returns only orgs with an active membership.
* `users`: readable for users sharing a membership with `current_org()` via a policy on an `EXISTS` join (index-backed).
* `audit_logs`: `INSERT` allowed with check; `SELECT` with org policy; no `UPDATE/DELETE` grants at all.
* `kill_switches`: global rows (`organization_id IS NULL`) readable by all.
* `integration_credentials`: RLS **plus** column/table grants: only role `adpilot_vault` can `SELECT ciphertext`; the app switches to it via `SET LOCAL ROLE adpilot_vault` inside the credential repository only. (Removes accidental ciphertext reads from generic code.)

**Client-level access is not in RLS** for MVP. Reason: it would require per-request arrays of client ids and complex policies on every table, hurting performance and debuggability. Client scoping is enforced in L1/L2 and covered by L4 tests. (Revisit if a regulated customer requires DB-level client isolation — Q-06.)

### 3.3 Performance

RLS predicate `organization_id = const` is sargable; all indexes lead with `organization_id`. Policies avoid functions that are not `STABLE`/`LEAKPROOF`. `current_setting(..., true)` is stable within a statement.

## 4. Tenant context propagation

```python
@dataclass(frozen=True)
class TenantContext:
    organization_id: UUID
    actor: Actor                # UserActor(user_id) | SystemActor(job) | AgentActor(agent_run_id, on_behalf_of)
    client_scope: ClientScope   # ALL | set[UUID]  (resolved permissions)
    request_id: str
    trace_id: str
```

| Entry point | How context is established |
|---|---|
| HTTP | Dependency chain: verify JWT → resolve user → load membership for `{org_id}` path param (404 if none) → resolve permissions → bind `TenantContext` in `contextvars` → DB session hook sets RLS settings |
| Background job | Every job payload contains `organization_id` (required field of `TenantJob` base) and actor. The worker middleware validates the org is active, binds context, and opens the DB transaction with settings. Jobs without org (platform maintenance) must be declared `PlatformJob` and run under `adpilot_platform_ops` with explicit audit. |
| Workflow step | Inherits `organization_id` from `workflow_runs` row (loaded under RLS of that org — the engine first reads the run with the job's org). Mismatch → hard failure + security alert. |
| Agent run | `AgentContext` = `TenantContext` + `client_id` + allowed tool set. Tools are closures bound to the context; agents cannot pass an org id or client id parameter to tools (ids not in their scope are rejected at the facade). |
| Provider webhooks / OAuth callback | Org derived from the server-side `oauth_states` row (state lookup), never from query params. |
| Billing webhook | Org derived from `provider_customer_id` → `subscriptions` lookup with platform role, then context bound. |
| Periodic tasks (run inside every worker; no separate scheduler process — spike Q-04) | Iterate orgs with `adpilot_platform_ops` to **enqueue** per-org jobs only; they never process tenant data themselves. Platform metrics use aggregate-only SECURITY DEFINER functions (`app.workflow_health_stats`). |

## 5. Cross-tenant attack paths and controls

| Path | Control |
|---|---|
| IDOR: `GET /v1/organizations/A/campaigns/{id-of-B}` | Membership check for A; RLS for A hides B's row → 404 |
| Org switch confusion in UI | Org in URL path; BFF never stores "current org" server-side as an implicit default for API calls |
| Linking A's campaign to B's ad account | Composite FK `(organization_id, ad_account_id)` fails |
| Job enqueued with wrong org | Job context validation: referenced entities are loaded under that org's RLS → not found → job fails closed |
| Agent asked (by injected text) to read "client X of another agency" | Tools have no org/client parameters; facade enforces `AgentContext.client_id` |
| Shared external ad account connected by two orgs | Separate `ad_accounts` rows per org; metrics stored per org; no cross-org dedup |
| Caches | All cache keys prefixed `org:{org_id}:`; no cross-tenant cache entries; LLM prompt caching is provider-side per request (no cross-tenant content in shared prefixes beyond static system prompts) |
| Object storage | Keys `org/{org_id}/client/{client_id}/…`; access only via pre-signed URLs generated after authz; bucket not public; URL TTL ≤ 15 min |
| Logs/traces | `organization_id` attribute on spans for debugging; no tenant data payloads in logs |
| Search/vector indexes (post-MVP pgvector) | Same table-level RLS; ANN queries always filtered by org |
| Admin/support access | Break-glass role, time-boxed, ticket reference required, fully audited, visible to the tenant in their audit log |

## 6. Audit logging

* Written **in the same transaction** as the change (so no action without audit, no audit without action).
* Covers: authentication-relevant events received from BFF (login, logout), membership/role changes, client access grants, integration connect/disconnect, credential refresh failures, approvals, publish actions, every `ad_operation` state change, optimization decisions, kill switch toggles, policy changes, data exports, break-glass access, org deletion.
* Per-org hash chain (`hash = SHA-256(prev_hash || canonical(row))`) computed in an insert trigger with advisory lock per org to serialise; periodic verification job.
* Tenants can view and export their audit log (`audit.read`).

## 7. Tenant isolation testing (summary; see TESTING_STRATEGY.md)

1. **Schema lint**: every table with `organization_id` has RLS enabled+forced+policy; every FK to a tenant table is composite.
2. **Two-tenant fixture tests**: for every API endpoint (enumerated from OpenAPI), call with org A credentials targeting org B ids → expect 404/403, never 2xx with data.
3. **Raw SQL test**: as `adpilot_app` with `app.org_id=A`, `SELECT count(*)` on each table returns only A rows.
4. **Job tests**: enqueue jobs with mismatched org/entity → fail closed.
5. **Agent tool tests**: tool calls with foreign ids → rejected.
6. **No-context test**: query without context returns zero rows.
