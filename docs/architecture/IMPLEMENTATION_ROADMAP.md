# Implementation Roadmap

Assumed team: 3–5 engineers (2 backend, 1–2 frontend/full-stack, 0.5 DevOps), 1 product/design, founder handling platform approvals. Durations are estimates for planning, not commitments.

## 0. Critical path is external, not technical

Platform approvals gate production value. **Start these in week 1** (see ADVERTISING_API_FEASIBILITY.md §7):

| Track | Lead time (estimate) | Unblocks |
|---|---|---|
| Google Cloud project (paid billing), OAuth consent screen verification, **brand verification**, Explorer → Basic access | Weeks; Standard access audit ~10 business days later | Real Google read (M4) and publish (M5) |
| Meta business portfolio + **Business Verification**, app, FLfB config | Weeks | Meta dev-tier on own accounts (M6) |
| Meta App Review (Advanced Access for `ads_management`, `ads_read`, `business_management`) — needs working UI screencasts | Weeks after UI exists | Meta production for client accounts (M6) |
| Meta Full Access tier (≥ 500 successful calls / 15 days, < 15% errors) | 2–3 weeks of steady read traffic | Production rate limits |
| TikTok developer registration + app review | Unknown (Investigate) | M9 |
| Legal: ToS, DPA, privacy policy, sub-processor list | Weeks | Brand verification, App Review, GA |

## 1. Milestones

| # | Milestone | Scope | Exit criteria |
|---|---|---|---|
| **M0** | Foundation & walking skeleton (4–5 wks) | Repo structure, CI/CD, Compose stack, IaC skeleton (staging), FastAPI app factory, settings, structured logging + OTel, Alembic + roles + RLS helpers, tenancy (orgs, memberships, invitations), identity (OIDC via Keycloak locally), access (roles/permissions/authorize), audit (hash chain), BFF login in Next.js with org selection shell, Procrastinate + workflow engine skeleton (one demo workflow), MockProvider skeleton, `core.security` crypto/KMS envelope, isolation test suite + schema lint; **spikes**: ADK custom `BaseLlm` + structured output + callbacks (Q-03), Procrastinate locks/abort semantics (Q-04) | Two orgs created, members invited, cross-tenant suite green, deploy to staging via pipeline, demo workflow survives worker kill |
| **M1** | Clients & intelligence (3 wks) | Clients CRUD, client memberships, knowledge sources (uploads + SSRF-safe crawl), model router v1 (OpenAI + Gemini, ledger, credits), Business Analyst agent + brand profile, run inspector UI | Analysis workflow produces validated profile with citations; costs recorded; eval suite v1 |
| **M2** | Strategy & creatives (4 wks) | Strategy agent + editor, Creative agent (copy), asset pipeline (scan/re-encode), image generation step, creative versions, format specs for Google/Meta | Creative variants pass format checks 100%; assets scanned |
| **M3** | Campaign model, compliance, approvals — mocked publish (5 wks) | Normalized campaign model, versions + hashing, validation, Compliance reviewer (rules + agent), approvals module (policies, SoD, client approver role), ad_operations gateway + ledger + reconciliation against MockProvider, publish workflow, kill switch | Invariant suites I-2, I-4 green with fault injection; full journey E2E on mock |
| **M4** | Google Ads read integration + analytics (4 wks) | OAuth connect, account discovery & client assignment, structure/status sync, performance sync (GAQL SearchStream), metrics partitions, analytics UI, freshness indicators | Real data from own test/production accounts (Explorer/Basic); quota tracking in place |
| **M5** | Google Ads publishing (3 wks) | Google adapter mutations (Search + Performance Max first), mapping goldens, reconciliation by tag, publish on real accounts (internal agency pilot) | Pilot campaigns published from ADPILOT with zero duplicates; drift detection working |
| **M6** | Meta integration (5 wks) | FLfB + system user tokens, discovery, Insights (sync + async), mutations (campaign/ad set/creative/ad), adaptive rate limiting, App Review submission | App Review approved (external dependency); Full Access tier reached |
| **M7** | Optimization — recommendations (3 wks) | Performance Analyst + Optimization agents, guardrail engine, policies UI, recommendations queue, backtests | Engine property tests green; recommendations reviewed by pilot users |
| **M8** | Optimization — approval & controlled automation (3 wks) | Approval-required mode, controlled automation with CAS preconditions, cooldowns, outcome measurement, DPIA sign-off | Automation pilot on internal accounts for 2 weeks without guardrail breach |
| **M9** | Reporting & billing (4 wks) | Report definitions, Reporting agent, PDF rendering, share links; Stripe billing, entitlements, usage metering, dunning flows | Paid beta possible |
| **M10** | TikTok (4–6 wks, after access) | Adapter (auth, discovery, reporting, mutations), regional checks | Contract tests on sandbox/test advertiser |
| **GA hardening** | (4 wks) | External pentest, load tests, DR drill, SOC2-readiness gap analysis, documentation, support tooling | Pentest criticals/highs fixed; SLOs met for 4 weeks in beta |

Parallelism: frontend shells advance with each backend milestone; M4 can start during M3 (different engineers); App Review preparation overlaps M5/M6.

## 2. Recommended first implementation milestone: M0 "Foundation & walking skeleton"

Why first: every invariant (tenant isolation, audit, idempotent jobs, encrypted credentials) is far cheaper to build in than retrofit, and two technology bets (ADK custom model adapter; Procrastinate semantics) must be validated before agents and publishing are built on them.

**M0 deliverables (definition of done)**
1. Monorepo layout per BACKEND_ARCHITECTURE.md §8, CI pipeline with all static gates.
2. Docker Compose stack: Postgres, Redis, MinIO, Keycloak, Mailpit, OTel LGTM; `make dev` works from clean checkout.
3. Alembic baseline: roles, `app` schema, `organizations`, `users`, `user_identities`, `memberships`, `invitations`, `roles`, `role_permissions`, `clients` (minimal), `client_memberships`, `audit_logs` (partitioned, hash chain), `workflow_runs`, `workflow_steps`, `processed_events`, Procrastinate schema; RLS helper migration function used by all tenant tables.
4. Tenant context: HTTP dependency chain, SQLAlchemy `after_begin` hook, `TenantJob` middleware; fail-closed behaviour tested.
5. `access.authorize` with code-defined permission catalogue + system roles seeded.
6. Next.js BFF: login/logout with Keycloak, session in Redis, `/api` proxy with CSRF/Origin checks, org selector, empty navigation shell with permission gating.
7. Workflow engine v0: start/step/wait/cancel/retry; demo workflow with a fake-LLM agent step via ADK `RouterLlm` adapter; run inspector JSON endpoint.
8. `core.security`: envelope encryption with KMS (LocalStack/KMS-compatible stub locally), SSRF-safe fetch stub with tests.
9. Tenant isolation suite + schema lint running in CI (blocking).
10. Staging environment via Terraform, deployed by pipeline, observability dashboards for API and jobs.
11. Spike reports for Q-03 and Q-04 committed to `docs/architecture/spikes/`.

Explicitly **not** in M0: real ad platform calls, real LLM calls in CI, billing.

## 2a. M0 status (updated 2026-12-15, staging window 1)

**Status: M0 VERIFIED ON AWS STAGING. One closing step is left: a fully green `deploy-staging` run.**
Details and evidence: [infra/terraform/STAGING_READINESS.md](../../infra/terraform/STAGING_READINESS.md) §6–§7.

On 2026-12-15 staging (`kampely.my`, account 246152664939, eu-central-1) was applied and deployed
through `deploy-staging` (run 49589342406). All 14 definition-of-done items now have AWS evidence:
* migrations on RDS;
* healthy services;
* tenant isolation (smoke test on `https://app.kampely.my`);
* the AWS KMS provider with the real task roles (CloudTrail-confirmed);
* worker queue durability across a worker outage;
* CloudWatch logs, EMF metrics and alarms → SNS.

The pipeline run itself stopped at "Wait for stable services" because of a web bind-address bug
(fixed in PR #15 and applied with the same image tag via Terraform). The next `deploy-staging` run
must go fully green and must re-run the smoke test with the logout-cookie fix (PR #16) before M0 is
formally closed. Code-level evidence from 2026-11-30 (CI runs 46466327538 / 46465644985) still applies.

"Verified" in the table below means: executed locally and/or in GitHub Actions. AWS verification
is tracked separately in STAGING_READINESS.md §6–§7.

### Done
| # | Deliverable | Evidence | Verified |
|---|---|---|---|
| 1 | Monorepo + CI gates | `ci.yml`: ruff, mypy --strict, import-linter, OpenAPI drift, ESLint, tsc, vitest, build, browser E2E, secret scan, dependency audits, image builds + Trivy, **actionlint + pin check** | local + CI (actionlint: CI) |
| 2 | Compose stack, `make dev` | `infra/compose/` | local |
| 3 | Baseline schema: forced RLS, composite FKs, audit hash chain, workflow tables, Procrastinate | migrations 0001–0006 (0006 = forward fix for databases created by the original, pre-ADR-0019 0001; upgrade-path equivalence test); schema lint | local + CI |
| 4 | Tenant context (HTTP, DB hook, jobs), fail-closed | isolation suite incl. OpenAPI-driven sweep | local + CI |
| 5 | `access.authorize`, system roles | seed-vs-code test | local + CI |
| 6 | BFF login/logout, Redis sessions, CSRF/Origin, org shell | browser E2E against Keycloak 26.8.2 | local + CI |
| 7 | Workflow engine incl. pause/resume, crash recovery | integration tests incl. SIGKILL | local + CI |
| 8 | Envelope encryption (local provider), SSRF-safe fetch; **KMS fail-closed**: `local` only in local/ci, staging/production default `unavailable` | unit tests | local + CI |
| 9 | Nonce-based CSP | E2E asserts zero violations | local + CI |
| 10 | Docker image builds in CI, non-root, Trivy gates: CRITICAL blocking **incl. unfixed**; fixable HIGH blocking for own images; all HIGH reported | `ci.yml` images matrix | local + CI |
| 11 | Queue load test | `spikes/loadtest-queue-2026-11-30.md` (shared 4-vCPU host) + staging runbook | local |
| 12 | RDS-compatible role model (no BYPASSRLS) | ADR-0019; bootstrap as non-superuser admin every test run | local + CI (not on RDS) |
| 13 | **Worker observability baseline**: `platform.emit_queue_metrics` (EMF: depth, oldest age, running, stalled, failed, retried, active workers, heartbeat age, start-latency p95, workflow failures; serialised by queueing lock + run lock, no retry), CloudWatch alarms (`Maximum`, duplicate-safe); no `PutMetricData` needed (EMF via logs). OTel is wired in the worker but **off in staging** (no collector yet) | unit + integration tests; Terraform validate | local + CI (CloudWatch: not on AWS) |
| 14 | **`/readyz`**: DB reachable, schema present, DB revision vs Alembic head (DB ahead stays ready) | 4 integration cases + DB-ahead case | local + CI |
| 15 | **AWS CI trust hardening**: exact immutable OIDC subjects, no PR/fork access, plan/apply state split, scoped plan read policy (no ReadOnlyAccess), apply role guard rails, staging permissions boundary, PassRole per role/service, split apply policy (IAM size limit), state bucket without Bucket Key (KMS encryption-context condition) | `terraform test` 13 runs; IAM scenario check 45 cases (local evaluator); S3 operation inventory of `init`/`plan` recorded with Terraform 1.13.5 against an S3 emulator; workflow trust check; Trivy IaC | local + CI — **plan role NOT verified operational on AWS** (Access Analyzer, policy simulator, real `plan`, real tokens: not run) |
| 16 | **Supply chain**: actions pinned to commit SHAs, all images pinned to digests, Dependabot, pinned pip-audit | `scripts/check-workflow-pins.sh` | local + CI |

### Outstanding (not complete)
| Item | Status | Blocked by |
|---|---|---|
| **Staging on AWS** | **deployed and verified 2026-12-15** (STAGING_READINESS §7). Left: one fully green `deploy-staging` run with PR #15/#16 and a smoke re-run | owner approval of the `staging` environment |
| OIDC subject verification with a real token | `deploy-staging` assumed the deploy role via the `environment:staging` subject (verified). The `plan-staging` job (plan role) has not run yet | next push to `main` with `AWS_TERRAFORM_PLAN_ROLE_ARN` set |
| IAM Access Analyzer validation | `scripts/validate-iam-policies.sh` written; rendering verified offline | AWS credentials |
| Load test on staging-class RDS | runbook written, not run | staging |
| AWS KMS key provider | **verified on AWS 2026-12-15** (DoD 11): api encrypt-only, worker decrypt-only, encryption context enforced; CloudTrail-confirmed | — |
| OTel traces on AWS (ADOT → X-Ray) | not implemented | follow-up |
| `/readyz` checks Redis | not implemented. (The `api` ECS container **liveness** check on `/healthz` exists — `envs/staging/ecs.tf`; readiness is deliberately not used for ECS health so a pending migration never kills running tasks.) | follow-up |
| Email delivery of invitations | not implemented (link shown once) | M1/M2 |
| Unfixed HIGH findings in the backend base image (`python:3.13-slim`, Debian) | 53 HIGH, **0 fixable** on 2026-11-30 (util-linux family, sqlite, `openssl`/`libssl3` = `fix_deferred`); reported in every CI run (Trivy "all HIGH" step), not gating — the fixable-HIGH and all-CRITICAL gates pass | Debian fixes; evaluate a smaller/distroless base before production |
| Local stack: MinIO image `minio/minio:RELEASE.2025-09-07T16-13-09Z` (`infra/compose`) | could not be pulled during review (Docker Hub "repository does not exist", quay 401; observed through a proxy — confirm on a normal network). `make dev` may fail on a clean machine; CI is unaffected (it does not use MinIO) | replace with a maintained, digest-pinned S3-compatible image |
| AWS verification gaps | Verified: real plan/apply, OIDC deploy token, RDS migrations, EMF extraction, alarms. Still open: plan role in CI, stalled-job recovery on AWS (worker killed mid-job), load test on RDS, RDS `db.t4g.micro` memory pressure, CloudWatch Logs KMS `AccessDenied` noise | follow-up windows |
| Keycloak HIGH (Guava 33.6.0 → 33.7.2, CVE-2026-102554) | documented; no patched upstream image exists (not even nightly); options A–D in the findings report | Q-22 decision |
| ADR-0020 data-classification gate | **implemented in M1 step 1 (2026-12-15)**: router gate, redaction, operator-only org flags with audit; CloudWatch alarm on refusals not yet in Terraform | alarm: next staging window |
| Q-08 AI data terms | **open**; no customer data to external models | CTO + Legal |

## 3. Release strategy

* Private alpha (internal agency + 2–3 friendly agencies) after M5.
* Paid beta after M9 (Google + Meta, recommendations + approval mode).
* GA after hardening; controlled automation entitlement only for Agency Pro/Enterprise and after DPIA.
