# Open Questions and Unresolved Decisions

Each item states the default the architecture currently assumes, so work can proceed; the owner must confirm or change it by the deadline.

| ID | Question | Current default / assumption | Impact if changed | Owner | Decide by |
|---|---|---|---|---|---|
| Q-01 | **Production IdP hosting** (self-hosted Keycloak HA vs managed OIDC) | **M1 decided 2026-11-30**: keep Keycloak + standard OIDC, no auth architecture changes in M1 (ADR-0004 addendum). Production hosting still open | Low (standard OIDC; config change) | CTO | Before commercial launch |
| Q-02 | ~~Gwenflow requirement~~ | **Closed 2026-11-30**: product owner confirmed no Gwenflow, ADK only (ADR-0006) | — | Product | Closed |
| Q-03 | ~~ADK custom model adapter~~ | **Closed 2026-11-30**: feasible — see [spikes/Q-03](spikes/Q-03-adk-router-adapter.md) | — | Backend | Closed |
| Q-04 | ~~Procrastinate semantics~~ | **Closed 2026-11-30**: sufficient; crash recovery verified; throughput still to be load-tested before GA — see [spikes/Q-04](spikes/Q-04-procrastinate-semantics.md) | — | Backend | Closed |
| Q-05 | External client approvers: membership of role `org_member` with no org perms vs dedicated "guest" membership type and separate login experience | Org membership with restricted role + client_approver client role | Low–Medium (UX, seat counting) | Product | M3 start |
| Q-06 | Client-level isolation in RLS (not only org-level) for regulated customers | App-layer only (L1/L2 + tests) | Medium (policies on all tables, performance) | CTO | Before first Enterprise deal |
| Q-07 | Legal review of retention periods (audit 6 y, invoices 10 y, ops ledger 24 m + archive), processor/controller roles, DPA template | As in DATABASE_ARCHITECTURE.md §5 | Low (config) | Legal | Before beta |
| Q-08 | AI provider data terms (DPA, GDPR, EU processing, retention, training) for the exact APIs/models | **Open.** Interim policy in force: no real customer data to external AI providers; synthetic/controlled test data only; adapters and routing development continue ([AI_DATA_HANDLING.md](AI_DATA_HANDLING.md)) | High: blocks AI features on customer data | CTO + Legal | Before any customer data reaches a model |
| Q-09 | Conversion data: server-side forwarding (Meta CAPI, TikTok Events API, Google Data Manager API) and offline conversions — in scope post-MVP? | Out of MVP; requires DPIA and separate feasibility | High (end-customer PII, new data flows) | Product | After M8 |
| Q-10 | Meta token strategy: non-expiring business-integration system user tokens vs 60-day expiring tokens with re-issue | Prefer expiring if re-issue can be automated without user interaction; else non-expiring + strict controls | Low | Backend lead | M6 |
| Q-11 | Billing provider (Stripe + Stripe Tax vs Paddle MoR) and plan prices/limits | Stripe proposed; plan table in BILLING_ARCHITECTURE.md is a draft | Low (port abstraction) | Founder/Finance | M9 start |
| Q-12 | Launch markets and UI languages (affects TikTok regional availability, compliance rule packs, i18n) | EU first; UI en + de + sk/cs | Medium | Product | M1 |
| Q-13 | Error tracking: Sentry (EU) vs Grafana-only | Grafana-only in MVP, revisit at beta | Low | DevOps | M2 |
| Q-14 | ~~Cloud provider~~ | **Closed 2026-11-30**: AWS, eu-central-1 (ADR-0013). Staging Terraform written, not applied | — | CTO | Closed |
| Q-15 | Google Ads campaign types in MVP (Search + Performance Max) and whether Video/Demand Gen creation is feasible in v26 | Search + PMax first | Low–Medium | Product + Backend | M5 start |
| Q-16 | TikTok: developer access, rate limits, sandbox, regional restrictions (portal not machine-readable) | Mocked until verified by a human with portal access | High for TikTok timeline | Founder/Ops | Before M10 |
| Q-17 | Approval expiry default (7 days) and whether client approval is mandatory by default | 7 days; client approval optional per client policy | Low | Product | M3 |
| Q-18 | Do agencies need to manage clients' Business Center/MCC structures from ADPILOT (account creation, linking)? | No (out of scope; Explorer access excludes account creation anyway) | Medium | Product | M4 |
| Q-19 | AI-generated content disclosure obligations (EU AI Act transparency, platform labels) | Store provenance metadata; set platform AI-labels where APIs support it; compliance agent rule | Medium (legal) | Legal | M2 |
| Q-20 | Google refresh token now requires passkey authentication by authorising user — onboarding impact | Document in connect flow; support article | Low | Product | M4 |

| Q-21 | AWS account(s), Route 53 zone, protected trusted branch and GitHub environment `staging` | Needed to apply `infra/terraform` (nothing applied yet). Checklist: infra/terraform/README.md "Before bootstrap" | Blocks staging | Founder/Ops | Before M1 integration testing |
| Q-22 | Production Keycloak/IdP topology and Keycloak upstream CVE handling. Upstream `quay.io/keycloak/keycloak:26.8.2` (digest `sha256:7e66a96e…`) has 1 **fixable** HIGH: `com.google.guava:guava` 33.6.0-jre → fixed 33.7.2, CVE-2026-102554 (DoS via unthrottled memory allocation), `opt/keycloak/lib/lib/main/com.google.guava.guava-33.6.0-jre.jar`; plus 4 HIGH **without a fix** in UBI packages (OpenJDK CA distrust, 3× sqlite-libs) — [spikes/keycloak-image-findings-2026-11-30.md](spikes/keycloak-image-findings-2026-11-30.md) | No patched upstream image exists yet (latest release 26.8.2 and nightly both ship 33.6.0). Options: wait (A), rebuild with Guava 33.7.2 after compatibility tests (B), vendor build (C), exposure reduction (D). CI blocks every CRITICAL (incl. unfixed) and reports all HIGH | Low–Medium | CTO | Before launch |

## Challenged requirements (recorded transparently)

1. **"Google ADK and Gwenflow working together"** — rejected; confirmed by product owner (ADR-0006, Q-02 closed).
2. **"Orchestrator Agent" as autonomous coordinator** — replaced by deterministic workflow engine + intent-router agent; see AI_AGENT_ARCHITECTURE.md §1.
3. **`conversion_events` table** — not stored in MVP (data protection); metrics only.
4. **Keycloak** — kept for local, CI, staging and M1 (Q-01 decision 2026-11-30, no auth architecture change in M1); production hosting (self-hosted HA vs managed OIDC) still open under Q-01/Q-22.
5. **MinIO** — local/CI only; managed S3 in production.
6. **TikTok parity at launch** — not feasible to commit before access and limits are verified.
