# Deployment and DevOps Architecture

## 1. Environments

| Env | Purpose | Data | Ad platform access | AI |
|---|---|---|---|---|
| `local` | Developer machines (Docker Compose) | Seed data | MockProvider; optional own test accounts | Fake LLM by default; real keys opt-in |
| `ci` | Automated tests | Ephemeral DB per job | MockProvider + recorded fixtures | Fake LLM; nightly eval job with real models |
| `staging` | Integration, demos, App Review screencasts | Synthetic + internal agency | Real test/dev accounts (Google Test/Explorer, Meta Limited, TikTok sandbox if available) | Real, low quotas |
| `production` | Customers | Real | Approved access levels | Real |

Separate cloud accounts for `staging` and `production` (blast-radius isolation); separate OAuth apps/projects where platforms allow (Google Cloud project per env; Meta app per env; TikTok app per env).

## 2. Local development (Docker Compose)

```yaml
# infra/compose/docker-compose.yml (outline)
services:
  postgres:   image: postgres:17        # with init script: roles adpilot_app/migrator/platform_ops, extensions
  redis:      image: redis:7            # or valkey/valkey:8
  minio:      image: minio/minio        # S3-compatible; bucket init job
  keycloak:   image: quay.io/keycloak/keycloak  # realm export with test users/clients (local IdP)
  mailpit:    image: axllent/mailpit    # SMTP sink + UI
  otel-collector: image: otel/opentelemetry-collector-contrib
  grafana-lgtm: image: grafana/otel-lgtm   # all-in-one Grafana+Loki+Tempo+Prometheus for local
  migrate:    build: backend; command: alembic upgrade head; depends_on: postgres
  api:        build: backend; command: uvicorn adpilot.main_api:app --reload
  worker:     build: backend; command: procrastinate worker (all queues)
  web:        build: frontend; command: next dev
```

* One command bootstrap (`make dev` / `just dev`): build, migrate, seed (demo org, clients, mock ad accounts with synthetic metrics).
* Backend tooling: `uv` for Python deps, `ruff`, `mypy`, `pytest`, `import-linter`. Frontend: `pnpm`, ESLint, Prettier, `tsc --noEmit`, Vitest, Playwright.
* Image versions pinned to exact tags/digests in Phase 2.

## 3. Configuration and secrets

* 12-factor: configuration via environment variables, validated at startup by a Pydantic `Settings` model (fail fast on missing/invalid).
* Naming: `ADP_DB_URL`, `ADP_REDIS_URL`, `ADP_S3_BUCKET`, `ADP_OIDC_ISSUER`, `ADP_OIDC_AUDIENCE`, `ADP_KMS_CREDENTIALS_KEY_ID`, `ADP_GOOGLE_ADS_OAUTH_CLIENT_ID`, `ADP_META_APP_ID`, `ADP_TIKTOK_APP_ID`, `ADP_OPENAI_API_KEY`, `ADP_GEMINI_API_KEY` (or Vertex AI config), `ADP_STRIPE_SECRET_KEY`, `ADP_STRIPE_WEBHOOK_SECRET`, `ADP_SESSION_KEYS`, `ADP_ENV`, `ADP_MODEL_REGISTRY_PATH`, feature flags `ADP_FF_*`.
* Secrets: AWS Secrets Manager → ECS task definition `secrets` → env at start. Non-secret config in SSM Parameter Store/task definition. Local: `.env` (gitignored) + `.env.example` committed.
* Feature flags: simple DB/ENV-based flags per org (provider enablement, automation mode) — no external flag service in MVP.

## 4. AWS topology (accepted, ADR-0013 — AWS eu-central-1)

### 4a. Staging as built in Terraform (2026-11-30, **not yet applied**)
`infra/terraform/envs/staging` implements this section with these staging-specific choices (details,
costs and runbook in `infra/terraform/README.md`):
* **Low-cost, disposable profile by default** (AWS credit budget ~100 USD; `infra/terraform/STAGING_READINESS.md` §8):
  staging exists only for verification windows and is torn down with the `destroy-staging` workflow.
* 2 AZs, S3 gateway endpoint, no interface endpoints; data subnets without internet route. Default
  `task_networking = "public"`: **no NAT gateway**, ECS tasks in the public subnets with public IPv4s
  (security groups admit no internet traffic to tasks); `"nat"` restores private tasks + single NAT.
* ALB + ACM + Route 53 (`app.` → web, `auth.` → Keycloak) + AWS WAF (off by default in staging, `enable_waf`); **no CloudFront** yet. The API is not
  routed on the ALB; web reaches it through **ECS Service Connect** (`http://api:8000`).
* ECS Fargate services web, api, worker, Keycloak 26.8.2 (all **Fargate Spot** by default, small sizes); one-off tasks `migrate` and
  `db-bootstrap`. Images from ECR (immutable tags = git SHA); base images from **ECR Public** mirrors.
* RDS PostgreSQL 17 **single-AZ** `db.t4g.micro`; ElastiCache **Valkey 8** single node; S3 `assets`/`raw`.
* KMS `data` + `credentials` keys; Secrets Manager with ephemeral, write-only generated values.
* CloudWatch logs/alarms → SNS → e-mail; account-wide AWS Budget (gross of credits); GitHub OIDC roles (plan / apply / deploy).

### 4b. Target production topology

```mermaid
flowchart TB
  U[Users] --> CF[CloudFront + AWS WAF]
  CF --> ALB[Application Load Balancer]
  subgraph VPC["VPC eu-central-1 (3 AZ)"]
    subgraph Private["Private subnets"]
      WEB[ECS Fargate: web x2+]
      API[ECS Fargate: api x2+]
      WRK[ECS Fargate: worker pools<br/>interactive · ai · ad_ops · sync · default]
      SCH["Periodic tasks: inside every worker task (no scheduler service)"]
      OTC[ECS: otel-collector x2]
      NAT["NAT GW + egress proxy<br/>(domain allow-list)"]
    end
    subgraph Data["Isolated subnets"]
      RDS[(RDS PostgreSQL 17<br/>Multi-AZ, PITR 35 d)]
      EC[(ElastiCache Redis/Valkey<br/>Multi-AZ)]
    end
  end
  ALB --> WEB & API
  WEB --> API
  API & WRK & SCH --> RDS & EC
  API & WRK --> S3[(S3 buckets<br/>assets · reports · raw-payloads · exports)]
  API & WRK --> KMS[(KMS)] & SM[(Secrets Manager)]
  WRK --> NAT --> EXT[Ad platforms · Model providers · Email · AV]
  API & WRK & WEB --> OTC --> OBS[Grafana Cloud or self-hosted LGTM]
  ECR[(ECR images)] -.-> WEB & API & WRK & SCH
```

* **Compute**: ECS Fargate services; autoscaling on CPU/memory (api, web) and on queue depth metric (worker pools).
* **Database**: RDS PostgreSQL Multi-AZ, `db.r7g.large` class start, storage autoscaling, Performance Insights; RDS Proxy optional (transaction pooling compatible with `SET LOCAL`); read replica added when analytics queries need it.
* **Redis API**: ElastiCache for **Valkey** Multi-AZ, TLS + AUTH (Redis-protocol compatible).
* **Object storage**: S3 buckets with SSE-KMS, versioning on assets/reports, lifecycle rules matching retention, Block Public Access.
* **Edge**: CloudFront + WAF managed rules + rate-based rules; TLS 1.2+; HSTS.
* **Egress control**: outbound via NAT + forward proxy with domain allow-list (googleads.googleapis.com, graph.facebook.com, business-api.tiktok.com, api.openai.com, generativelanguage.googleapis.com / Vertex endpoints, Stripe, email provider, AV service, observability endpoint, client websites only through the SSRF-safe fetcher path).
* **IaC**: Terraform; state in a versioned, KMS-encrypted S3 bucket with **S3-native locking** (`use_lockfile`, no DynamoDB table); one root module per environment (`infra/terraform/envs/<env>`); CI roles split into plan (read-only + lock file) and apply (protected environment), with a permissions boundary on every role the stack creates (infra/terraform/README.md).

Equivalent GCP mapping (if chosen): Cloud Run (services + worker pools), Cloud SQL, Memorystore, GCS (S3 interoperability or native client behind storage port), Cloud KMS, Secret Manager.

## 5. Deployments and CI/CD

```mermaid
flowchart LR
  PR[Pull request] --> CI1[Lint · typecheck · unit tests · import contracts]
  CI1 --> CI2["Integration tests (Postgres, Redis, MinIO containers)<br/>tenant isolation suite · migration up/down · OpenAPI drift"]
  CI2 --> CI3[Frontend: typecheck · unit · Playwright on Compose stack]
  CI3 --> SEC["SAST (Semgrep/Bandit) · dependency audit · secret scan · Trivy image scan · SBOM"]
  SEC --> MERGE[Merge to main]
  MERGE --> BUILD["Build & sign images (cosign) → ECR"]
  BUILD --> STG[Deploy staging: migrate task → api/worker/web rolling]
  STG --> SMOKE[Smoke + E2E against staging<br/>+ nightly agent evals]
  SMOKE --> APPROVE{Manual approval}
  APPROVE --> PROD[Deploy production: migrate → rolling / blue-green for web+api]
  PROD --> VERIFY[Post-deploy checks · error budget watch · auto-rollback on health failure]
```

* GitHub Actions; trunk-based development with short-lived branches; conventional commits; semantic version tags for releases.
* **Migrations** run as a one-off ECS task with the migrator role **before** rolling out new app versions; expand/contract discipline guarantees old app version works with new schema.
* Workers drain gracefully (SIGTERM → stop fetching jobs, finish current with timeout; long jobs are resumable by design).
* Rollback: redeploy previous image (schema is backward compatible by policy). Data rollback only via PITR (incident procedure).

## 6. Backups and disaster recovery

* RDS automated backups + PITR 35 days; daily snapshot copied to a separate backup account/region (encrypted, EU region pair e.g. eu-west-1) — RPO 5 min / RTO 4 h.
* S3 versioning + cross-region replication for `assets` and `reports` buckets.
* Monthly restore drill into an isolated environment; verified by automated checks (row counts, RLS still enforced, audit chain valid).
* Redis is non-durable by design (rebuildable: rate limit buckets, caches, sessions → users re-login).

## 7. Monitoring and logging

> **AWS default (ADR-0016 addendum):** CloudWatch Logs (awslogs driver, KMS-encrypted log groups),
> CloudWatch metrics/alarms → SNS, Container Insights, AWS Budgets. OTel traces via an ADOT collector to
> X-Ray/CloudWatch are a follow-up; Grafana remains optional on top of the same telemetry.

* **Telemetry**: OpenTelemetry SDKs in FastAPI (auto-instrumentation: FastAPI, SQLAlchemy, httpx, redis, psycopg), worker (custom spans per job/step/agent/llm/tool/ad-op), Next.js (server spans). OTLP → Collector (attribute scrubbing, tail sampling: keep errors + slow + 10% baseline) → Grafana-compatible backend (Grafana Cloud for MVP to avoid operating Loki/Tempo/Mimir; self-hosted LGTM is the exit option).
* **Logs**: JSON to stdout via `structlog` (backend) and `pino` (web) with `trace_id`, `span_id`, `request_id`, `organization_id`, `actor`, no secrets/PII (redaction processors + collector filters). Retention 30 days hot.
* **Metrics/SLOs**: API availability & latency SLOs, job queue latency, sync freshness, ad-op unknown count, LLM error rate & cost, IdP errors. Alerting via Grafana Alerting → PagerDuty/Opsgenie (or email/Slack for MVP).
* **Health checks**: `/healthz` (process alive); `/readyz` (M0: database reachable, schema present, DB revision vs code Alembic head — DB *ahead* stays ready because migrations are expand/contract; Redis not yet checked); worker liveness via Procrastinate heartbeat → `ActiveWorkers` / `WorkerHeartbeatAgeSeconds` EMF metrics and alarms; synthetic login + read journey every 5 min (planned).
* **Error tracking**: Sentry (EU region) optional for frontend/backend exception grouping (Q-13); otherwise Grafana.

## 8. Capacity starting point

| Service | Initial | Scale trigger |
|---|---|---|
| web | 2 × 0.5 vCPU / 1 GB | CPU > 60% |
| api | 2 × 1 vCPU / 2 GB | CPU > 60%, p95 latency |
| worker-interactive | 2 × 0.5 vCPU | queue age > 10 s |
| worker-ai | 2 × 1 vCPU | queue age > 60 s (bounded by AI rate limits) |
| worker-ad_ops | 1 × 0.5 vCPU (per-account locks) | queue age > 30 s |
| worker-sync | 2 × 1 vCPU | sync backlog |
| RDS | r7g.large Multi-AZ | CPU > 60%, IOPS |

## 9. Growth path (documented, not built)

* Read replica for analytics → then dedicated analytical store (ClickHouse / BigQuery) only when metric queries exceed replica capacity (ADR-0012 revisit trigger: > 500M metric rows or p95 analytics > 2 s).
* Split `ad_ops`/`sync` workers into separate services — already separate pools, same image.
* Extract a service (e.g., provider sync) only when team or scale requires independent deployability (ADR-0001 revisit).
* Multi-region (US data residency) by deploying a second regional stack with its own DB (orgs pinned to region); global control plane only for routing/billing.
