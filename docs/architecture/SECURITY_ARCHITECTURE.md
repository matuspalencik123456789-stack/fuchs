# Security Architecture

Baseline: OWASP ASVS 4.x Level 2 for the web/API, OWASP Top 10 for LLM Applications for AI features, GDPR for personal data. Threats and their mitigations are catalogued in [THREAT_MODEL.md](THREAT_MODEL.md); this document defines the controls.

## 1. Trust boundaries

```mermaid
flowchart LR
  subgraph Internet
    B[Browser]
    ADP[Ad platforms]
    LLMP[Model providers]
    WEBS["Client websites<br/>(untrusted content)"]
    STR[Billing webhooks]
  end
  subgraph DMZ[Public edge]
    WAF[CDN/WAF + TLS]
  end
  subgraph App[Private subnets]
    WEB[web BFF]
    API[api]
    WRK[worker]
  end
  subgraph Data[Data subnets]
    PG[(Postgres)]
    RD[(Redis)]
    S3[(Object storage)]
    KMS[(KMS / Secrets Manager)]
  end
  B -- TB1 --> WAF --> WEB --> API
  STR -- TB2 signed --> WAF --> API
  WRK -- TB3 egress allow-list --> ADP & LLMP
  WRK -- TB4 SSRF-safe fetch --> WEBS
  API & WRK --> PG & RD & S3 & KMS
```

TB1 user input · TB2 webhook input · TB3 third-party API responses (treated as untrusted data) · TB4 arbitrary web content (hostile by default).

Staging deviation (low-cost profile, no real data — `infra/terraform/STAGING_READINESS.md` §8): the app
tasks run in **public** subnets with public IPv4s instead of private subnets (no NAT gateway) and without
WAF. Inbound control is then the security groups alone (internet → ALB only; no rule admits internet
traffic to a task); the data tier keeps no internet route. Production uses the topology above.

## 2. Identity and session security

* OIDC Authorization Code + PKCE; confidential client in the BFF. MFA enforced for `org_owner`/`org_admin` (IdP policy) and recommended for all; enterprise SSO (SAML/OIDC federation) via IdP for Enterprise plan.
* Session cookie `__Host-adp_sid`: `HttpOnly; Secure; SameSite=Lax; Path=/`; opaque id → server-side session (Redis, encrypted tokens). Idle timeout 8 h, absolute 7 days, re-auth (`max_age`) for sensitive actions: connecting integrations, changing roles, enabling automation, kill switch disengage, data export.
* Access tokens: short-lived (5–10 min), audience `adpilot-api`, RS256/ES256 only; JWKS cached with rotation support; `alg=none`/HS confusion rejected.
* Logout: BFF destroys session + IdP RP-initiated logout; back-channel logout endpoint revokes sessions.
* Session revocation on membership removal: API checks membership per request (cached ≤ 60 s), so removed users lose access within a minute even with a valid token.

## 3. Authorization

* Central policy decision point `access.authorize(principal, permission, resource)`; deny by default; every route declares its permission (CI test fails if a router lacks a permission dependency, except an explicit allow-list like `/healthz`).
* Resource-level checks always load the resource **within tenant context** then check client scope.
* State-based rules (cannot publish unless approved) live in domain services, not controllers.
* Separation of duties configurable per org: author ≠ approver; policy loosening requires second approver.
* Privilege escalation guards: users cannot grant roles higher than their own; last owner cannot be removed; role changes audited and notified to org owners.

## 4. Data protection

| Data | At rest | In transit | Extra |
|---|---|---|---|
| Postgres | Managed encryption (KMS, AES-256) | TLS 1.2+ required (`sslmode=verify-full`) | RLS, column-level restrictions |
| Ad platform tokens | **Envelope encryption**: per-credential data key (AES-256-GCM) encrypted by KMS CMK; AAD = `org_id|integration_id|provider` (prevents ciphertext swapping between tenants) | — | Decrypted only in worker/API memory inside `with_credentials` context; never logged, never sent to agents/frontend; crypto-shred on disconnect |
| Object storage | SSE-KMS | TLS | Private bucket, block public access, pre-signed URLs ≤ 15 min, per-org prefixes |
| Redis | Managed encryption + TLS + AUTH | TLS | No durable secrets except encrypted BFF session payloads |
| Backups | Encrypted (KMS), separate account/vault for copies | — | 35-day PITR; monthly restore test |
| Logs | Encrypted at provider | TLS | PII scrubbing in collector |

Key management: KMS CMKs per environment, automatic annual rotation; data keys re-wrapped on rotation lazily; separate CMK for credentials vs general data.

## 5. Secrets management

* **AWS (implemented in Terraform, not yet applied):** every credential is in Secrets Manager (KMS `data` key),
  injected by ECS per service — each service's execution role can read **only its own** secrets. Generated values
  are Terraform *ephemeral* values written through *write-only* arguments, so they never appear in state; the
  RDS master password is managed and rotated by RDS. CI authenticates with GitHub OIDC (no access keys).
* Runtime secrets (DB passwords, IdP client secret, OpenAI/Gemini API keys, Stripe keys, Google OAuth client secret, Meta app secret, TikTok app secret, session encryption key) in **AWS Secrets Manager**, injected at container start as env vars via task definitions (never baked into images, never in git).
* Rotation: DB credentials 90 days (automated), provider app secrets yearly or on incident, session keys support key ring (current + previous).
* Local dev uses `.env` files excluded by `.gitignore`; `detect-secrets`/gitleaks in pre-commit and CI.
* Meta `appsecret_proof` used on all Graph API calls with tokens (where applicable).

## 6. Token lifecycle for ad platforms

* Store minimal scopes; record granted scopes; health check job verifies tokens daily (cheap read call).
* Google: refresh access tokens on demand; handle `invalid_grant` → `reauth_required`.
* Meta: business-integration system user tokens; prefer 60-day expiring variant with scheduled re-issuance if workable (Q-10).
* TikTok: long-term token; revocation detection via error codes; allow user-initiated revoke from ADPILOT (calls revoke endpoint).
* Disconnect = revoke at provider (best-effort) + delete credential + `integrations.revoked` event + pause automation for affected clients.

## 7. Application security controls

| Threat class | Control |
|---|---|
| SQL injection | SQLAlchemy Core/ORM with bound parameters only; raw SQL forbidden outside reviewed `repository` files (lint rule); DB role least privilege |
| XSS | React escaping; no `dangerouslySetInnerHTML` except sanitised Markdown (DOMPurify allow-list); **nonce-based CSP implemented (M0)** in `frontend/src/proxy.ts`: `script-src 'self' 'nonce-…' 'strict-dynamic'` (no `unsafe-inline`/`unsafe-eval` in production), `style-src 'self' 'nonce-…'`, `object-src 'none'`, `base-uri 'none'`, `frame-ancestors 'none'`, `form-action 'self' <IdP origin>`; no prerendered pages (a static page cannot carry a nonce). Verified in the browser E2E (zero violations) and by a negative test (injected inline handler blocked). Note: under `'strict-dynamic'`, script inserted by already-running trusted script is allowed — CSP is a second line of defence, not a substitute for escaping |
| CSRF | SameSite=Lax cookies + BFF checks `Origin`/`Sec-Fetch-Site` on state-changing requests + custom header requirement (`X-ADP-CSRF` double-submit token) |
| SSRF | `ssrf_safe_fetch`: resolve DNS once, block private/link-local/metadata ranges (IPv4+IPv6), disallow redirects to blocked ranges, http(s) only, ports 80/443, max 5 MB, 10 s, no credentials; runs in worker with egress through a proxy that enforces the same policy |
| File uploads | Pre-signed PUT to quarantine prefix → `finalize` job: size limits, magic-byte sniffing, allow-list (PNG, JPEG, WebP, GIF, MP4, MOV, PDF for knowledge sources), image re-encode (strips EXIF/payloads), ffprobe for video in sandboxed process with CPU/mem/time limits, malware scan (ClamAV sidecar or cloud AV), dimension/duration checks → move to `ready/` |
| Deserialization | JSON only; Pydantic strict models; no pickle |
| Mass assignment | Explicit request schemas per endpoint; no ORM model binding |
| Rate limiting & abuse | Per-IP and per-user limits at edge/WAF and API (Redis sliding window); stricter on auth, invitations, AI generation, exports; per-org AI quotas |
| Dependency risk | Lockfiles, Renovate, `pip-audit`/`npm audit`, container scanning (Trivy), SBOM per image |
| Headers | HSTS (preload), `X-Content-Type-Options`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy` |
| Webhooks | Stripe signature verification + timestamp tolerance + event id dedupe |

## 8. AI-specific controls

* No side-effecting tools for agents (see AI_AGENT_ARCHITECTURE.md §4); tool allow-lists + `before_tool_callback` authz.
* Untrusted content isolation and delimiting; outputs schema-validated; URL allow-lists in creatives.
* System prompts contain no secrets; tenant data never mixed across tenants in one prompt.
* Output filtering for secrets/PII before logging.
* Cost/abuse controls via per-run and per-org budgets.
* Model provider data terms: no training on customer data; retention minimised (Q-08).

## 9. Approval and financial enforcement

Covered in CAMPAIGN_LIFECYCLE.md §5 and OPTIMIZATION_ENGINE.md. Security-relevant properties:
* Approval decisions bound to content hash; verified at execution.
* Single mutation gateway; operations require an authorization proof verified by the gateway.
* Kill switches checked before every operation.
* Absolute-value budget operations + compare-and-set preconditions.

## 10. Secure background jobs

* Job payloads contain ids only (no secrets, no tokens, minimal PII); validated Pydantic schema per job type.
* Tenant context mandatory (`TenantJob`); platform jobs explicitly typed and restricted.
* Jobs re-authorize: they re-check that the initiating user still has the permission for user-initiated long-running jobs (e.g., publish) at execution time.
* Workers run as non-root, read-only root FS, no inbound ports; egress restricted to allow-listed hosts (ad platforms, model providers, email, AV, observability).

## 11. Audit logging

* Append-only, hash-chained per org, written transactionally (MULTI_TENANCY.md §6).
* Security event stream also exported to observability backend for alerting (failed logins spikes, permission denials spikes, cross-tenant access attempts (404 bursts on foreign ids), kill switch engagement, token decryption failures).

## 12. Tenant isolation testing

See MULTI_TENANCY.md §7 and TESTING_STRATEGY.md §4 — mandatory CI gate.

## 13. Security operations

* Environments isolated in separate cloud accounts (dev/staging/prod).
* Least-privilege IAM per service (task roles). On the **credential CMK**: the `api` role has only `kms:GenerateDataKey`/`kms:Encrypt` (it stores tokens during the OAuth callback but can never read them back); the `worker` role has `kms:Decrypt` (all provider calls, including post-connect account discovery, run in workers). A compromised API process therefore cannot exfiltrate stored ad-platform tokens.
* Break-glass production access via SSO + time-boxed role + session recording; audited.
* Incident response runbook, 72-hour GDPR breach notification process, security contact `security.txt`.
* Pentest before GA and annually; bug bounty post-GA.

## 14. GDPR architecture checklist

| # | Item | Architecture response | Status |
|---|---|---|---|
| 1 | Roles | ADPILOT = **processor** for agency/client data processed on agency's behalf; **controller** for its own account/billing data. DPA with agencies; agencies have their own DPAs with clients | Design ✔ / legal Q-07 |
| 2 | Records of processing (Art. 30) | Data inventory maintained from DB catalogue (DATABASE_ARCHITECTURE.md) | To do in M0 |
| 3 | Data minimisation | No end-customer PII in MVP (no conversion events, no customer lists); agents receive business data only | ✔ |
| 4 | Lawful basis & purpose limitation | Contract for service delivery; analytics on product usage under legitimate interest with opt-out | Legal review |
| 5 | Sub-processors | Cloud host (EU region), IdP, model providers (OpenAI, Google), Stripe, email provider, observability vendor → published list + notification of changes | To publish |
| 6 | International transfers | EU hosting; model providers and IdP may transfer to US → EU-US Data Privacy Framework / SCCs; EU-processing endpoints where available; tenant setting `ai_data_residency=eu` | Design ✔ / vendor check Q-08 |
| 7 | Data subject rights | Export (user profile, memberships, audit entries about the user) and erasure (anonymise user, keep audit with pseudonym) endpoints/runbooks; agencies handle client-contact data via UI | M0–M2 |
| 8 | Retention | Defined per table (DATABASE_ARCHITECTURE.md §5) + automated jobs | Design ✔ |
| 9 | Security of processing (Art. 32) | This document | ✔ |
| 10 | Breach notification | Detection (alerts) + runbook + 72 h | M1 |
| 11 | DPIA | Required before: automated optimization at scale (financial impact), conversion data processing (post-MVP) | Q-09 |
| 12 | Privacy by default | Org data region, minimal logging, AI training opt-out by default, share links expire | ✔ |
| 13 | Children's data / special categories | Not processed; compliance agent flags special ad categories | ✔ |
| 14 | Cookie/consent | Product app uses strictly necessary cookies only; marketing site separate | ✔ |
| 15 | Tenant deletion | 30-day grace then hard delete + crypto-shred + object deletion; backups age out in 35 days | Design ✔ |
