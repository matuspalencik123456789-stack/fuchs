# AWS staging — readiness for the first deployment

**Status: M0 CODE COMPLETE — AWS STAGING DEPLOYMENT IN PROGRESS.** Nothing has been planned
against, applied to or deployed in AWS. Every "verified" below names where it was verified;
"AWS" never appears unless it ran there.

## 1. How `TRUSTED_BRANCH` gates everything

`vars.TRUSTED_BRANCH` is a **repository** variable (job-level `if:` is evaluated before an
environment is attached, so an environment variable would not work there).

| Workflow / job | Trigger | Gate | What it can do |
|---|---|---|---|
| `terraform` / `static` | every PR + push | none (no `id-token`) | fmt, validate, offline tests, IAM scenarios, Trivy IaC |
| `terraform` / `plan-staging` | push | `event == push` **and** `TRUSTED_BRANCH != ''` **and** `ref == refs/heads/$TRUSTED_BRANCH` **and** `AWS_TERRAFORM_PLAN_ROLE_ARN != ''` | OIDC token → plan role (read-only) → `terraform plan` |
| `deploy-staging` / `deploy` | `workflow_dispatch` only | `TRUSTED_BRANCH != ''` **and** ref match (job `if` + first step) + environment `staging` (reviewer, branch policy) | OIDC → deploy role (images, one-off tasks) and apply role (Terraform) |
| `oidc-subject-check` (both jobs) | `workflow_dispatch` only | same branch gate; second job also environment `staging` | prints allow-listed claims only; no AWS |

Enforced in CI by `scripts/check-workflow-trust.py` (every `id-token: write` job must carry the
branch gate; PR-triggerable workflows additionally `event == push`). While `TRUSTED_BRANCH` is
unset no job requests an OIDC token (observed: `plan-staging` skipped with 0 steps in
[run 46465644985](https://github.com/matuspalencik123456789-stack/fuchs/actions/runs/46465644985)).

## 2. OIDC subjects the IAM trust policies expect

| Role | Exact `sub` (StringEquals) | `aud` |
|---|---|---|
| `adpilot-gha-terraform-plan` | `repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:ref:refs/heads/main` | `sts.amazonaws.com` |
| `adpilot-gha-terraform-apply-staging`, `adpilot-staging-gha-deploy` | `repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:environment:staging` | `sts.amazonaws.com` |

Owner id 271151704 and repository id 1477607508 are read from the GitHub API. The immutable
`OWNER@ID/REPO@ID` format applies to repositories created after 2026-07-15 per GitHub's OIDC
reference (this one: 2026-11-30) — **not yet observed in a real token**. Verify with
`oidc-subject-check` (step 4 below) before bootstrap; it prints `sub`, never the token. The
environment subject contains no ref, so the `staging` environment's branch policy is part of
the trust boundary.

## 3. Prerequisites

### A. GitHub (owner runs `scripts/github-staging-foundation.sh`; nothing here touches AWS)
| Item | Value | Step |
|---|---|---|
| Trusted branch | `main`, created at a commit whose 9 required checks are green | `create-main <sha>` |
| Default branch | `main` (Dependabot and new PRs then target it) | `create-main` |
| Ruleset on `main` | PR required (0 approvals — single maintainer), required checks `backend`, `frontend`, `e2e`, `security`, `workflow-lint`, `images (backend)`, `images (web)`, `images (keycloak)`, `static` from the GitHub Actions app (id 15368), branch up to date, no force push, no deletion, no bypass | `protect-main` |
| Environment `staging` | required reviewer = owner; *prevent self-review* **off** (a sole maintainer must be able to approve; the approval is still a deliberate manual step); deployment branches = `main` only; **no secrets** | `staging-env` |
| `TRUSTED_BRANCH` | `main` — only after the three steps above | `trusted-branch` |
| AWS role variables | `AWS_ACCOUNT_ID`, `TF_STATE_BUCKET`, `AWS_TERRAFORM_PLAN_ROLE_ARN`, `AWS_TERRAFORM_APPLY_ROLE_ARN`, `STAGING_DOMAIN`, `STAGING_ROUTE53_ZONE_ID`, `STAGING_ALARM_EMAIL`, later `AWS_DEPLOY_ROLE_ARN` — set only from real bootstrap/staging outputs | after bootstrap |

No AWS secret, key or token is ever stored in GitHub (OIDC only).

### B. AWS — must exist before bootstrap (owner)
| Item | Notes |
|---|---|
| Dedicated staging AWS account | not production; account id needed for `aws_account_id` / bucket name |
| Short-lived admin access for the one-time bootstrap | IAM Identity Center / SSO session preferred; never static keys in CI |
| Region `eu-central-1`, service quotas for Fargate/RDS/NAT/EIP | defaults are normally sufficient |
| GitHub OIDC provider | created by bootstrap (`create_github_oidc_provider = true`) unless one already exists in the account (then set `false`) |

**Not** needed for bootstrap: a domain or hosted zone (see E).

### C. Created by Terraform
* **bootstrap** (human, local state, once): state bucket `adpilot-tfstate-<account>` (versioned, SSE-KMS, **no Bucket Key** — required by the KMS encryption-context condition, public access blocked, TLS-only), state KMS key + alias, OIDC provider, plan role, apply role (two policies), state policies, permissions boundary `adpilot-staging-boundary`. Route 53 statements exist only when
  `staging_route53_zone_id` is set — then scoped to exactly that zone; without it the CI roles have
  no Route 53 access (tested in `modules/ci_iam_policies/tests` and `bootstrap/tests`).
* **envs/staging** (first apply by a human, later by `deploy-staging`; low-cost disposable profile by default — §8): VPC/subnets/endpoints/flow logs (NAT only with `task_networking = "nat"`), ALB + ACM + Route 53 records (WAF only with `enable_waf = true`), ECS cluster/services/task definitions/roles (under `/adpilot/staging/` with the boundary), RDS PostgreSQL 17 (encrypted, private, deletion protection, backups 7 d, managed master secret), Valkey, S3 buckets, ECR repositories, KMS `data` + `credentials` keys, Secrets Manager secrets (write-only values), CloudWatch log groups + alarms, SNS, budget, the GitHub deploy role. State locking: S3 lock file (`use_lockfile`), no DynamoDB.

### D. Information only the owner can supply
AWS account id · alarm e-mail · who approves staging deployments (default: the owner) · approval of
the first `terraform apply` (bootstrap and staging) · later: the staging domain (E).

### E. Needed only before the staging plan (not for bootstrap)
| Item | Notes |
|---|---|
| A domain the project owns | not purchased yet — the branding decision is open |
| Public Route 53 hosted zone for the staging (sub)domain, delegated from the parent | zone id + domain; ACM DNS validation needs working delegation |
| Bootstrap re-applied with `staging_route53_zone_id` | adds exact-zone Route 53 read (plan role) and record changes (apply role) |
| `STAGING_DOMAIN`, `STAGING_ROUTE53_ZONE_ID` repository variables | the staging stack rejects empty or wildcard values |

## 4. Ordered path to the first deployment
| # | Action | Who | Touches AWS | Evidence it worked |
|---|---|---|---|---|
| 1 | `scripts/github-staging-foundation.sh check <sha>` then `create-main <sha>` | owner | no | `verify` shows default branch `main` |
| 2 | `protect-main`, `staging-env` | owner | no | `verify` |
| 3 | `trusted-branch` | owner | no | `verify` |
| 4 | Actions → `oidc-subject-check` on `main` (approve the environment job) | owner | no | printed `sub` values equal §2 |
| 5 | `scripts/validate-iam-policies.sh render … && … validate` with the admin session (read-only Access Analyzer) | owner | read-only API | no ERROR / SECURITY_WARNING |
| 6 | Review `terraform plan` of `bootstrap` (first run: local override), **approve** its apply, then immediately `terraform init -migrate-state` into `bootstrap/terraform.tfstate` and confirm `terraform plan` = no changes (README §1) | owner | **creates** IAM/S3/KMS | `terraform output`; state object in the bucket |
| 7 | Set the AWS role variables from the outputs | owner | no | `verify` |
| — | **Blocked until a domain exists (§3 E):** delegate the hosted zone, set `staging_route53_zone_id`, review + approve the bootstrap re-apply (only the two Route 53 statements change) | owner | **creates** a hosted zone; updates 2 IAM policies | bootstrap plan shows exactly those changes |
| 8 | Push/merge to `main` → `terraform` / `plan-staging` runs with the plan role | CI | read-only | green job, plan in summary — **first real proof the plan role works** |
| 9 | Review that plan; first `envs/staging` apply with `desired_count=0` (human, admin session) | owner | **creates** billable resources | apply output |
| 10 | `deploy-staging` with `run_db_bootstrap=true` (and `apply_infra_changes=true` only after reviewing the guard's plan) | owner | yes | smoke checks, healthy services |

## 5. Watch list for the first real plan/apply (not verifiable offline)
* IAM read actions derived from AWS provider v6.74 source: S3 bucket refresh = `HeadBucket` (→ `s3:ListBucket`, now granted on staging buckets); OIDC data source looked up by ARN (no `iam:ListOpenIDConnectProviders`); write-only secret versions refresh via `ListSecretVersionIds` (the plan role has **no** `GetSecretValue`). Role tags come from `GetRole` — if a plan reports `iam:ListRoleTags` denied, add exactly that action to the IAM read statements.
* KMS encryption-context condition on the state key (object ARN under `staging/`).
* RDS: `db-bootstrap` as the RDS master user (no superuser), `rds.force_ssl`, PG 17 grants.
* CloudWatch EMF extraction from the worker log group; queue alarms.

## 6. Definition of done for M0 (tracker)
| # | Criterion | Status |
|---|---|---|
| 1 | Protected trusted branch | prepared (script), not applied |
| 2 | `staging` environment restricted | prepared (script), not applied |
| 3 | OIDC trust verified against the real repository/environment | **not verified** (needs step 4) |
| 4 | AWS bootstrap prerequisites | **bootstrap applied 2026-12-01** (§7); still missing: staging domain + hosted zone (§3 E), GitHub role variables (§3 A) |
| 5 | Real AWS `terraform plan` | bootstrap: planned + applied (owner login). Staging plan via the CI plan role: not run — blocked until DNS (§3 E) |
| 6 | Human review/approval of Terraform changes | process ready (guard in `deploy-staging`) |
| 7 | Staging deployed | no |
| 8 | Containers start, health checks pass | no |
| 9 | Migrations on RDS | no |
| 10 | Multi-tenant isolation in staging | no |
| 11 | KMS encryption with the **AWS-backed** provider | **implemented** (`AwsKmsKeyProvider`, offline tests with a KMS emulator; staging configured with `ADP_KMS_PROVIDER=aws`) — **not verified on AWS** until staging runs |
| 12 | Worker processing and recovery on AWS | no |
| 13 | CloudWatch logs, metrics, alarms | no |
| 14 | No unresolved critical issue | open items: Keycloak Guava HIGH (Q-22), 53 unfixed backend base-image HIGH, MinIO local image |

## 7. Evidence from AWS (read-only)
| Date | Check | Result |
|---|---|---|
| 2026-11-30 | Account state (CLI, read-only) | no state bucket, no OIDC provider, no `/adpilot/` IAM, no Route 53 hosted zone — nothing pre-exists |
| 2026-12-01 | `terraform plan` of `bootstrap` (local state, no zone, `trusted_branch=main`) | 23 resources to add, 0 to change, 0 to destroy; exact immutable OIDC subjects; state bucket SSE-KMS without Bucket Key; KMS rotation on |
| 2026-12-01 | IAM Access Analyzer `ValidatePolicy` on all 9 rendered documents | **0 ERROR, 0 SECURITY_WARNING**. 1 WARNING `SPECIFIC_GITHUB_REPO_AND_BRANCH_RECOMMENDED` on the apply trust policy — expected: the environment subject has no ref by GitHub design; the `staging` environment's branch policy (`main` only) is the control. 6 SUGGESTIONs: redundant actions/resources (cosmetic), audience qualifier, and `kms:*` with `aws:ResourceTag` (key-level actions validated clean individually; narrow `kms:*` to the observed action list after the first real apply) |

| 2026-12-01 | `terraform plan` of `bootstrap` from `main` (`fcb9c6d`, first-run local override) | 23 to add, 0 to change, 0 to destroy — identical to the reviewed plan |
| 2026-12-01 | **`terraform apply` of that saved plan** (owner-approved) | `Apply complete! Resources: 23 added, 0 changed, 0 destroyed.` |
| 2026-12-01 | State migration `local → s3://adpilot-tfstate-246152664939/bootstrap/terraform.tfstate` | migrated; object SSE `aws:kms` with the state key (no Bucket Key), versioned; follow-up `terraform plan`: **No changes**; local state files deleted |

Bootstrap outputs (no secrets; needed for the GitHub variables in §3 A):

| Output | Value |
|---|---|
| `state_bucket` | `adpilot-tfstate-246152664939` |
| `terraform_plan_role_arn` | `arn:aws:iam::246152664939:role/adpilot/adpilot-gha-terraform-plan` |
| `terraform_apply_staging_role_arn` | `arn:aws:iam::246152664939:role/adpilot/adpilot-gha-terraform-apply-staging` |
| `github_oidc_provider_arn` | `arn:aws:iam::246152664939:oidc-provider/token.actions.githubusercontent.com` |
| `staging_permissions_boundary_arn` | `arn:aws:iam::246152664939:policy/adpilot/adpilot-staging-boundary` |

The plan and Access Analyzer checks ran with the owner's interactive login; the apply ran with the
same login after explicit approval. Do **not** set `AWS_TERRAFORM_PLAN_ROLE_ARN` before the staging
domain exists: the `plan-staging` job would then fail on every push to `main`. The plan role itself is
still unproven until it runs a real plan in CI (runbook step 8).

## 8. Budget model — ~100 USD of AWS credit in total
The owner's spend limit is the account's ~100 USD credit, not a monthly figure. All numbers are
estimates from list prices (eu-central-1), **not verified against a bill**.

| What exists | Cost while it exists |
|---|---|
| bootstrap only (state bucket + KMS key + IAM/OIDC) — **today** | ~1 USD/month |
| staging, default low-cost profile, `desired_count = 1` | ~95 USD/month ≈ **3.2 USD/day** |
| staging with `desired_count = 0` (ALB, RDS, Valkey, secrets keep running) | ~2 USD/day |
| previous profile (NAT, WAF, on-demand, larger tasks) | ~200–230 USD/month ≈ 7 USD/day |

**Usage model: disposable staging.** Staging is not left running. Each verification window is:
1. `deploy-staging` (first time: the first-apply path in README §3–4),
2. verify the M0 definition of done (§6 items 7–13) and record evidence in §7,
3. **Actions → destroy-staging** the same day or within a few days.

A 3-day window costs ≈ 10 USD, so the credit covers several windows plus the bootstrap.

**Default low-cost profile** (variables in `envs/staging/variables.tf`):

| Variable | Default | Saves (≈/month) | Trade-off (acceptable for staging without real data, Q-08) |
|---|---|---|---|
| `task_networking` | `public` | ~25–30 (no NAT + its EIP; task IPv4 cost offsets part) | Tasks have public IPv4s; security groups are the only inbound control and admit no internet traffic to tasks; egress IPs are not fixed (third-party allow-listing impossible) |
| `enable_waf` | `false` | ~10 | No managed rule sets / rate limit in front of the ALB |
| `fargate_spot` | `true` | ~35 | Spot interruptions → short outages of web/api/Keycloak |
| task sizes (`ecs.tf`) | api/worker 0.25/0.5, Keycloak 0.5/1 | ~25 | Keycloak may need 1 GB+ headroom; raise if it OOMs |
| `db_instance_class` | `db.t4g.micro` | ~15 | 1 GB RAM PostgreSQL |
| `container_insights` | `disabled` | ~5–15 | Fewer per-task metrics; service CPU alarms remain |
| `log_retention_days` | `7` | small | Shorter log history |
| `disposable` | `true` | (makes destroy complete) | No final snapshot, buckets/ECR force-deleted, secrets deleted without recovery window |
| `deletion_protection` | `true` (unchanged) | — | Lifted only inside `destroy-staging` (Trivy AVD-AWS-0177 stays satisfied) |
| `monthly_budget_usd` | `40` | — | **Account-wide**, gross of credits; alerts at 50 %/80 % actual and 100 % forecast to `alarm_email` |

**Budget alert before staging exists:** the Terraform budget is created only with staging. Until then,
create one account-level budget by hand (Billing → Budgets → cost budget, ~40 USD/month, **uncheck
"credits"** under advanced options so credit-funded spend is visible) with the owner's e-mail.

