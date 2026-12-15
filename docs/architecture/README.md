# ADPILOT — Architecture Documentation (Phase 1)

> Status: Phase 1 architecture (reviewed) **plus the M0 implementation** in this repository · External documentation verified on **2026-11-30**.
> Implementation status and what is verified where (local/CI vs real AWS): [IMPLEMENTATION_ROADMAP.md §2a](IMPLEMENTATION_ROADMAP.md#2a-m0-status-updated-2026-11-30-m0-finalization). Documents describe the target architecture; where M0 differs, the document says so.

ADPILOT is a multi-tenant, AI-assisted advertising operations SaaS for digital marketing agencies. It analyses a client's business, proposes strategy and creatives, drafts campaigns for Google Ads, Meta Ads and TikTok Ads, publishes **only human-approved** campaigns, synchronises performance, and optimises within **deterministic** budget and permission guardrails.

## How to read this set

| # | Document | What it answers |
|---|---|---|
| 1 | [SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md) | What the system is, the non-negotiable invariants, the high-level diagram, final stack |
| 2 | [SYSTEM_COMPONENTS.md](SYSTEM_COMPONENTS.md) | Runtime components, how they communicate, all cross-cutting sequence diagrams |
| 3 | [BACKEND_ARCHITECTURE.md](BACKEND_ARCHITECTURE.md) | Module boundaries, ownership, dependencies, events, permissions |
| 4 | [FRONTEND_ARCHITECTURE.md](FRONTEND_ARCHITECTURE.md) | Next.js structure, BFF, navigation, screens |
| 5 | [DATABASE_ARCHITECTURE.md](DATABASE_ARCHITECTURE.md) | Entity catalogue, types, indexes, retention, migrations |
| 6 | [DATABASE_ERD.md](DATABASE_ERD.md) | Mermaid ER diagrams |
| 7 | [MULTI_TENANCY.md](MULTI_TENANCY.md) | Isolation model end to end (API, jobs, agents, RLS) |
| 8 | [AI_AGENT_ARCHITECTURE.md](AI_AGENT_ARCHITECTURE.md) | The 10 agents, their contracts, ADK vs workflow engine |
| 9 | [AI_MODEL_ROUTING.md](AI_MODEL_ROUTING.md) | Model registry, routing, cost, fallbacks, limits |
| 10 | [ADVERTISING_INTEGRATIONS.md](ADVERTISING_INTEGRATIONS.md) | Provider abstraction, adapters, capability matrix, mapping |
| 11 | [ADVERTISING_API_FEASIBILITY.md](ADVERTISING_API_FEASIBILITY.md) | What the platforms really allow, with sources and verification dates |
| 12 | [CAMPAIGN_LIFECYCLE.md](CAMPAIGN_LIFECYCLE.md) | State machine, versioning, approval invalidation |
| 13 | [OPTIMIZATION_ENGINE.md](OPTIMIZATION_ENGINE.md) | Modes, guardrails, idempotency, reconciliation |
| 14 | [SECURITY_ARCHITECTURE.md](SECURITY_ARCHITECTURE.md) | Controls, secrets, encryption, GDPR checklist |
| 15 | [THREAT_MODEL.md](THREAT_MODEL.md) | STRIDE-style threat catalogue and mitigations |
| 16 | [API_DESIGN.md](API_DESIGN.md) | REST conventions, errors, idempotency, endpoint map |
| 17 | [WORKFLOW_ARCHITECTURE.md](WORKFLOW_ARCHITECTURE.md) | Durable workflows, job queue, retries, scheduling |
| 18 | [BILLING_ARCHITECTURE.md](BILLING_ARCHITECTURE.md) | Plans, entitlements, usage metering |
| 19 | [DEPLOYMENT_ARCHITECTURE.md](DEPLOYMENT_ARCHITECTURE.md) | Environments, Compose, cloud topology, CI/CD |
| 20 | [TESTING_STRATEGY.md](TESTING_STRATEGY.md) | Test pyramid, tenant-isolation tests, agent evals |
| 21 | [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) | Milestones, external approval lead times |
| 22 | [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) | Unresolved decisions, owners, deadlines |
| — | [REVIEW.md](REVIEW.md) | Phase-end architectural quality review and resolved contradictions |
| — | [AI_DATA_HANDLING.md](AI_DATA_HANDLING.md) | Interim AI data policy until Q-08 (no customer data to external models) |
| — | [M1_PLAN.md](M1_PLAN.md) | M1 implementation plan (real model providers) |
| — | [spikes/](spikes/) | Spike, load-test and scan reports (Q-03, Q-04, queue load test + staging runbook, Keycloak image findings) |
| — | [../../infra/terraform/README.md](../../infra/terraform/README.md) | AWS staging infrastructure and runbook |
| — | [adr/](adr/) | Architecture Decision Records |

## Architecture Decision Records

| ADR | Title | Status |
|---|---|---|
| [0001](adr/0001-modular-monolith.md) | Modular monolith with enforced module boundaries | Accepted |
| [0002](adr/0002-backend-stack.md) | Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic | Accepted |
| [0003](adr/0003-tenant-isolation-rls.md) | Shared-schema multi-tenancy with PostgreSQL RLS + composite tenant FKs | Accepted |
| [0004](adr/0004-identity-oidc-bff.md) | External OIDC IdP, Next.js BFF sessions, authorization owned by ADPILOT | Accepted (Keycloak for M1; prod hosting open) |
| [0005](adr/0005-workflows-and-jobs.md) | Postgres-persisted workflow engine + Procrastinate job queue; Temporal deferred | Accepted |
| [0006](adr/0006-agent-runtime-adk.md) | Google ADK as agent runtime behind an internal port; Gwenflow not adopted | Accepted (confirmed) |
| [0007](adr/0007-model-router.md) | In-house model router over official provider SDKs | Accepted |
| [0008](adr/0008-money-representation.md) | Money as BIGINT micros + ISO-4217 currency | Accepted |
| [0009](adr/0009-ad-operations-gateway.md) | Single ad-platform mutation gateway with intent ledger and reconciliation | Accepted |
| [0010](adr/0010-versioning-and-approval-binding.md) | Immutable campaign versions; approvals bound to content hash | Accepted |
| [0011](adr/0011-deterministic-guardrails.md) | LLMs propose, deterministic policy engine authorises | Accepted |
| [0012](adr/0012-performance-storage.md) | Native Postgres partitioning for performance data; no TSDB/OLAP in MVP | Accepted |
| [0013](adr/0013-hosting-platform.md) | AWS eu-central-1, ECS Fargate, RDS, Valkey, S3, KMS, Secrets Manager, CloudWatch | Accepted (Q-14) |
| [0014](adr/0014-frontend-architecture.md) | Next.js App Router, BFF, TanStack Query, generated OpenAPI client | Accepted |
| [0015](adr/0015-billing-provider.md) | Stripe Billing behind a BillingProvider port | Proposed |
| [0016](adr/0016-observability.md) | OpenTelemetry → Collector → Grafana-compatible backend | Accepted |
| [0017](adr/0017-provider-abstraction.md) | Capability-based advertising provider abstraction | Accepted |
| [0018](adr/0018-rejected-infrastructure.md) | Rejected/deferred: Kubernetes, Kafka/Redpanda, Neo4j, dedicated vector DB | Accepted |
| [0019](adr/0019-rds-compatible-role-model.md) | Database role model without BYPASSRLS (Amazon RDS compatible) | Accepted |
| [0020](adr/0020-ai-data-classification-gate.md) | AI data-classification gate in the model router (enforces Q-08) | Accepted — **enforcement planned for M1 step 1, not implemented yet** |
| [0021](adr/0021-product-name-kampely.md) | Product name "Kampely"; `adpilot` stays the internal code name | Accepted |

## Conventions used in these documents

* **MUST / MUST NOT / SHOULD** follow RFC 2119 meaning.
* Confidence tags on external facts: **[Confirmed]** = read in official docs on the verification date; **[Requires approval]**; **[Restricted]**; **[Investigate]** = not verified; **[Mock]** = mock in early development.
* All timestamps are UTC `timestamptz`; all money is integer micros (see ADR-0008).
* "Org" = agency tenant (`organizations` row). "Client" = an agency's customer/advertiser.
