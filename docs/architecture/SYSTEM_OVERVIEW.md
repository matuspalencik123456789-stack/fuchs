# System Overview

## 1. Purpose

ADPILOT lets an agency run the advertising lifecycle for many clients from one workspace:

1. **Understand** a client's business (website, offer, audience, competitors, brand).
2. **Plan** a channel strategy and budget split across Google, Meta and TikTok.
3. **Produce** creatives (copy, images, video scripts) with brand consistency.
4. **Build** campaigns in a platform-neutral model, mapped to each platform.
5. **Review** for policy compliance and get **human approval**.
6. **Publish** exactly the approved version, idempotently.
7. **Measure** performance through scheduled synchronisation.
8. **Optimise** via recommendations, approval-gated actions, or bounded automation.
9. **Report** to clients.

## 2. Non-negotiable invariants

These are architectural, not features. Every design in this document set is checked against them (see [REVIEW.md](REVIEW.md)).

| # | Invariant | Enforced by |
|---|---|---|
| I-1 | No tenant can read or write another tenant's data, via API, job, agent, or SQL. | RLS + composite FKs + tenant context propagation + isolation test suite ([MULTI_TENANCY.md](MULTI_TENANCY.md)) |
| I-2 | Nothing is published or changed on an ad platform without human authorisation: either the **exact** version (by hash) was approved, or the change is an automated optimization that satisfies the bounds of an optimization policy that a human approved. Pauses (spend-reducing) by authorised users or kill switches are always allowed. | Approval binding (ADR-0010), policy approval + guardrail engine (ADR-0011), preconditions re-checked in worker |
| I-3 | LLMs never authorise money movement or platform mutations. Agents have **no write tools** to ad platforms. | Ad operations gateway (ADR-0009), guardrail engine (ADR-0011) |
| I-4 | Every external mutation is recorded as an intent **before** it is sent, and retried only after reconciliation. No duplicate campaigns or budget changes. | `ad_operations` ledger + idempotency keys + reconciliation |
| I-5 | Money is never a float. | BIGINT micros + ISO-4217 (ADR-0008) |
| I-6 | Every security-relevant and financial action is audited, append-only. | `audit_logs` + DB grants (no UPDATE/DELETE) |
| I-7 | Advertising spend is paid by the client directly to the platform. ADPILOT never holds ad spend. | Billing scope ([BILLING_ARCHITECTURE.md](BILLING_ARCHITECTURE.md)) |
| I-8 | OAuth credentials for ad platforms are encrypted at rest with envelope encryption and never exposed to the frontend or to agents. | Credential vault in `integrations` module |

## 3. High-level architecture

```mermaid
flowchart LR
  subgraph Users
    AG[Agency users]
    CL[Client approvers]
  end

  subgraph Edge
    CDN[CDN / WAF]
  end

  subgraph ADPILOT["ADPILOT (single cloud region, EU)"]
    WEB["Web app<br/>Next.js (SSR + BFF)"]
    API["API service<br/>FastAPI modular monolith"]
    WRK["Worker service<br/>same codebase, job runner"]
    SCH["Periodic tasks<br/>(inside every worker)"]
    PG[("PostgreSQL<br/>OLTP + RLS + job queue")]
    RD[("Redis<br/>rate limits, cache, pub/sub")]
    OBJ[("S3-compatible<br/>object storage")]
    OTEL["OpenTelemetry Collector"]
  end

  subgraph External
    IDP["OIDC Identity Provider"]
    GADS["Google Ads API"]
    META["Meta Marketing API"]
    TT["TikTok API for Business"]
    LLM["Model providers<br/>OpenAI · Gemini"]
    BILL["Billing provider<br/>(Stripe)"]
    MAIL["Email provider"]
    OBS["Grafana-compatible<br/>observability backend"]
  end

  AG & CL --> CDN --> WEB
  WEB -- "OIDC code flow + PKCE" --> IDP
  WEB -- "REST /v1 + bearer (server side)" --> API
  API --> PG & RD & OBJ
  WRK --> PG & RD & OBJ
  SCH --> PG
  API -- "enqueue (same tx)" --> PG
  WRK -- "ad operations via adapters" --> GADS & META & TT
  WRK -- "model router" --> LLM
  API -- "OAuth connect callbacks" --> GADS & META & TT
  API <-- "webhooks (signed)" --> BILL
  WRK --> MAIL
  API & WRK & WEB --> OTEL --> OBS
```

**Key choices visible in the diagram**

* One backend codebase deployed as two process types (`api`, `worker`) — a modular monolith (ADR-0001). Periodic jobs are produced by every worker (database de-duplicated); there is no separate scheduler process (M0 spike Q-04).
* PostgreSQL is the system of record **and** the job queue (Procrastinate), so enqueueing a job is transactional with the domain change that caused it (ADR-0005). Redis is auxiliary only (no durable state).
* All ad platform calls originate from workers through one gateway (ADR-0009); the API process only performs the OAuth code exchange (it can encrypt but never decrypt stored tokens); account discovery runs in workers.
* The browser never holds API access tokens; the Next.js server acts as a Backend-for-Frontend (ADR-0004, ADR-0014).

## 4. Final technology decisions

| Area | Decision | Notes / rejected alternatives |
|---|---|---|
| Frontend | Next.js 16 (App Router), React, TypeScript (strict), Tailwind CSS, shadcn/ui, TanStack Query, React Hook Form + Zod | Pages Router rejected; SPA-only rejected (BFF needed) |
| API client | OpenAPI 3.1 generated from FastAPI → generated TS client + Zod schemas | Hand-written clients rejected |
| Backend | Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2.x async, psycopg 3, Alembic | Django rejected (ORM/async fit, but heavier); Node backend rejected (AI/ads SDK ecosystem is Python-first) |
| Database | PostgreSQL 17 (managed), RLS, declarative partitioning, `pgcrypto`, optional `pgvector` | Per-tenant DBs rejected for MVP (ADR-0003) |
| Job queue / workflows | Procrastinate (Postgres-backed) + in-house durable workflow tables | Celery, Dramatiq, arq, Temporal evaluated (ADR-0005) |
| Cache / rate limiting | Redis 7 (or Valkey) | Not a system of record |
| Object storage | S3 (prod), MinIO (local/CI) | |
| Agent runtime | Google ADK 2.x (`google-adk`) behind `AgentRuntime` port | Gwenflow evaluated, not adopted for MVP (ADR-0006) |
| Models | OpenAI + Google Gemini via in-house model router | LiteLLM proxy rejected as a mandatory hop (ADR-0007) |
| Identity | OIDC/OAuth 2.0 with external IdP; Keycloak in local/CI; managed IdP in production (vendor TBD, OPEN_QUESTIONS Q-01) | Self-hosted Keycloak in prod deferred (ops burden) |
| Billing | Stripe Billing (+ Stripe Tax) behind `BillingProvider` port (proposed) | Paddle (MoR) alternative |
| Observability | OpenTelemetry SDKs → OTel Collector → Grafana-compatible backend (Tempo/Loki/Mimir or Grafana Cloud); structured JSON logs | |
| Packaging | Docker images; Docker Compose for local | Kubernetes rejected for MVP (ADR-0018) |
| Hosting | AWS eu-central-1: ECS Fargate, RDS PostgreSQL, ElastiCache, S3, KMS, Secrets Manager (proposed, ADR-0013) | GCP Cloud Run equivalent acceptable |

Versions observed on PyPI/npm on 2026-11-30: `fastapi 0.165.0`, `pydantic 2.14.4`, `sqlalchemy 2.1.9`, `procrastinate 3.12.0`, `google-adk 2.15.1`, `gwenflow 1.6.3`, `next 16.4.6`. Exact pins are set in Phase 2 lockfiles.

## 5. Scope boundaries (what ADPILOT is not)

* Not a payment intermediary for ad spend (I-7).
* Not a DSP or bidder: platforms' own bidding is used; ADPILOT adjusts settings.
* Not a general-purpose chat agent with free tool access: agents are task-specific with typed contracts.
* Not a CRM/conversion data processor in MVP: server-side conversion forwarding (Meta Conversions API, TikTok Events API, Google Data Manager API) is a post-MVP capability with its own DPIA (see [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) Q-09).

## 6. Quality attributes and targets (MVP)

| Attribute | Target |
|---|---|
| Availability (API) | 99.5% monthly (single region, multi-AZ) |
| API p95 latency (non-AI reads) | < 300 ms |
| RPO / RTO | 5 min (PITR) / 4 h |
| Performance freshness | Daily full + intraday refresh every 4 h for active campaigns (configurable per plan) |
| Tenants | 500 orgs, 10k clients, 50k ad entities, 5M metric rows/month without architectural change |
| Security | OWASP ASVS L2 as baseline; external pentest before GA |
