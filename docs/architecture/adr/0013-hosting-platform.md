# ADR-0013: AWS, eu-central-1 (Frankfurt), ECS Fargate and managed data services

* **Status**: Accepted — product owner decision 2026-11-30 (Q-14 closed)
* **Date**: 2026-11-30 (proposed) · 2026-11-30 (accepted)

## Context
EU-first customers (GDPR), a small team, containerised modular monolith with long-running workers,
need for managed PostgreSQL/Redis/object storage/KMS, and CI without long-lived cloud credentials.

## Decision
**AWS is the primary cloud provider; default region `eu-central-1` (Frankfurt).** Infrastructure is
Terraform (`infra/terraform/`), authenticated from GitHub Actions via OIDC role assumption only.

## Service evaluation

| Need | Service chosen | Why | Alternatives considered | Staging sizing |
|---|---|---|---|---|
| Containers | **ECS on Fargate** (+ Fargate Spot for workers) | No cluster/node operations; per-task IAM, awsvpc networking and security groups; Service Connect for web→api; circuit-breaker rollbacks | EKS (cluster ops, cost, ADR-0018); App Runner (no long-running worker/Spot/egress control); EC2 (patching) | web 0.25 vCPU/0.5 GB, api 0.5/1, worker 0.5/1 Spot, Keycloak 1/2 |
| PostgreSQL | **RDS for PostgreSQL 17** | Mature, PITR, Performance Insights, RDS-managed master secret; meets RLS needs | Aurora PostgreSQL (higher floor cost, little benefit at MVP scale); self-managed (ops) | `db.t4g.small`, single-AZ, gp3 20→100 GB, 7-day PITR |
| Cache / sessions / rate limits | **ElastiCache for Valkey 8** | Redis-protocol compatible (ioredis/redis-py unchanged), ~20 % cheaper than Redis OSS engine, TLS + AUTH, KMS at rest | ElastiCache Redis OSS; MemoryDB (durability not needed — Redis holds no system of record) | `cache.t4g.micro`, 1 node |
| Objects / creative assets | **S3** | SSE-KMS with bucket keys, lifecycle, versioning, pre-signed URLs; gateway endpoint avoids NAT cost | — | `assets` (versioned), `raw` (30-day expiry) |
| Keys | **AWS KMS** | CMKs with rotation; separate key for ad-platform credentials enables encrypt-only (api) vs decrypt (worker) IAM split | CloudHSM (unnecessary) | 2 CMKs |
| Secrets | **AWS Secrets Manager** | Native ECS injection (`valueFrom` with JSON keys), RDS-managed rotation for master user, KMS-encrypted; generated values written with Terraform write-only arguments (never in state) | SSM Parameter Store SecureString (cheaper, but no native RDS rotation integration and weaker per-secret policies) | 9 secrets |
| Logs & monitoring | **CloudWatch** (Logs, metrics, alarms, Container Insights) + SNS + AWS Budgets | Zero extra operations; `awslogs` driver; alarms on ALB/ECS/RDS/Valkey | Grafana Cloud as primary (kept as an option — ADR-0016 addendum) | 30-day retention, KMS-encrypted |
| Edge | ALB + ACM + Route 53 + AWS WAF | TLS termination, host routing (app/auth), managed rule groups, rate limiting | CloudFront in front (later, for static assets/latency) | 1 ALB, WAF with 3 managed groups + rate rule |
| CI credentials | GitHub OIDC → IAM roles | No long-lived access keys; roles bound to repo + PR / `staging` environment | IAM users with keys (rejected) | plan / apply / deploy roles |

## Consequences
* + Mature managed services and IAM/KMS controls; EU data residency in Frankfurt.
* + Same application images run locally (Compose) and on AWS; the app stays cloud-agnostic behind ports
  (storage, KMS, secrets via environment).
* − **Amazon RDS has no real superuser and cannot grant `BYPASSRLS`.** The platform-ops role was redesigned
  to use explicit RLS policies (ADR-0019); bootstrap SQL runs with RDS-master-equivalent privileges in CI.
* − Vendor-specific IaC; moving clouds would mean rewriting `infra/terraform` (not the application).
* − Single NAT gateway and single-AZ RDS in staging are cost trade-offs; production must use Multi-AZ RDS,
  ≥ 2 tasks per service and one NAT per AZ (infra/terraform/README.md "Known gaps").
* − 2026-12-01: with a ~100 USD AWS credit as the total budget, staging defaults to a low-cost,
  disposable profile (no NAT — tasks with public IPs behind security groups, no WAF, Fargate Spot,
  `db.t4g.micro`) and is destroyed between verification windows. Production keeps the private-subnet
  topology of DEPLOYMENT_ARCHITECTURE.md §4b (infra/terraform/STAGING_READINESS.md §8).
* Status of the staging stack: **written and statically verified, not applied** (no account access yet).
