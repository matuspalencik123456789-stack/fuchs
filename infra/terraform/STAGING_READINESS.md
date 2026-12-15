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
* **envs/staging** (first apply by a human, later by `deploy-staging`; low-cost disposable profile by default — §8): VPC/subnets/endpoints/flow logs (NAT only with `task_networking = "nat"`), ALB + ACM + Route 53 records (WAF only with `enable_waf = true`), ECS cluster/services/task definitions/roles (under `/adpilot/staging/` with the boundary), RDS PostgreSQL 17 (encrypted, private, deletion protection, backups 1 d (Free account plan limit, see `db_backup_retention_days`), managed master secret), Valkey, S3 buckets, ECR repositories, KMS `data` + `credentials` keys, Secrets Manager secrets (write-only values), CloudWatch log groups + alarms, SNS, budget, the GitHub deploy role. State locking: S3 lock file (`use_lockfile`), no DynamoDB.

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
Status as of **2026-12-15** (staging window 1). Every "verified" line is backed by a row in §7.

| # | Criterion | Status |
|---|---|---|
| 1 | Protected trusted branch | **verified** — ruleset `trusted-branch-main` active on `refs/heads/main`: no deletion, no force-push, PR required, 9 required checks |
| 2 | `staging` environment restricted | **verified** — every `deploy-staging` run waited for the owner's review before the job started (run 49589342406, both attempts). The branch policy itself was not readable through this session's GitHub proxy |
| 3 | OIDC trust verified against the real repository/environment | **verified** — `deploy-staging` assumed `adpilot-staging-gha-deploy` via the `environment:staging` subject. The plan role has not yet run in CI (`plan-staging` was skipped) |
| 4 | AWS bootstrap prerequisites | **done** — bootstrap applied 2026-12-01; Route 53 zone `kampely.my` added 2026-12-15; GitHub variables set |
| 5 | Real AWS `terraform plan` | **done** — bootstrap and staging planned and applied with the owner's login; staging plan after apply = No changes |
| 6 | Human review/approval of Terraform changes | **verified** — the guard in `deploy-staging` passed only with `apply_infra_changes`, after review |
| 7 | Staging deployed | **verified** — 194 resources; image `8735d6c` on api/worker/web/keycloak (destroyed again at the end of the window, see §7) |
| 8 | Containers start, health checks pass | **verified** after the HOSTNAME fix (§7) — 4/4 services steady, ALB targets healthy |
| 9 | Migrations on RDS | **verified** — one-off `db-bootstrap` and `migrate` tasks exited 0 |
| 10 | Multi-tenant isolation in staging | **verified** — `e2e/m0-smoke.mjs` on `https://app.kampely.my`: a member without client access sees 0 clients, a foreign org returns 404, CSRF-less mutation returns 403. Logout cookie clearing failed on staging → fixed in PR #16 (server-side session was destroyed: replayed id → 401); re-run after the next deploy |
| 11 | KMS encryption with the **AWS-backed** provider | **verified** — probe tasks with the real task roles: api `GenerateDataKey` ok and `Decrypt` denied; worker `Decrypt` ok, `GenerateDataKey` denied, wrong encryption context denied, wrong AAD rejected; CloudTrail confirms the calls with `adpilot:purpose=credential-dek` |
| 12 | Worker processing and recovery on AWS | **verified** (queue durability) — workflow started with the worker scaled to 0 stayed unprocessed for 30 s, then was completed by the replacement worker. **Not covered:** a worker killed *during* a job (stalled-job retry) — covered only by local tests |
| 13 | CloudWatch logs, metrics, alarms | **verified** — 7 KMS-encrypted log groups with events; 11 EMF metrics in `ADPILOT/Queue`; 18 alarms wired to SNS (e-mail subscription confirmed). `rds-memory` is in ALARM: see open items |
| 14 | No unresolved critical issue | **no critical issue open.** Open non-critical items: RDS `db.t4g.micro` memory pressure (FreeableMemory 64–84 MiB, swap up to 216 MiB); CloudWatch Logs `GenerateDataKey` AccessDenied noise from exec/flow-log roles (logs are written); logout cookie fix awaiting deploy; Keycloak Guava HIGH (Q-22); unfixed base-image HIGHs |

**M0 verdict:** all 14 criteria have evidence. Item 10 has one deferred re-run (logout cookie), and item 12 covers queue durability only (see its row).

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

### Staging window 1 — 2026-12-15 (owner login for Terraform; read-only checks via the AWS API)
| Time (UTC) | Check | Result |
|---|---|---|
| ~12:50 | Domain | `kampely.my` registered at Porkbun (Route 53 Domains is not available on the Free account plan); hosted zone `Z07027782I4HB1CSDK5ZO`; NS delegated, resolved via public DoH |
| ~13:10 | Bootstrap re-apply with the zone ID (owner-approved) | IAM only; plan/apply roles gain Route 53 rights on that zone only (policy v2, Sid `Route53StagingZone`); verify plan: No changes |
| ~13:20–14:05 | Staging first apply | 179/194, then stopped: `FreeTierRestrictionError` on RDS backup retention 7 → PR #14 (1 day + scoped Trivy ignore). Second apply hit `ExpiredToken` during the RDS wait → state recovered (force-unlock, `state push` of `errored.tfstate`, untaint after the instance was `available`), remaining 14 added. Verify plan: **No changes** |
| ~14:10 | Resources in AWS | RDS `db.t4g.micro` available, private, encrypted, deletion protection; Valkey TLS + at-rest encryption; ALB active; ACM cert ISSUED for `app.` + `auth.kampely.my`; 4 ECS services on FARGATE_SPOT; budget 40 USD (credits excluded); SNS e-mail subscription confirmed |
| 16:20–16:50 | `deploy-staging` run 49589342406 (attempt 2, owner-approved) | OIDC → deploy role ok; images built/pushed (`8735d6c`); guard passed; `db-bootstrap` exit 0, `migrate` exit 0; phase 2 rolled out. **Failed at "Wait for stable services":** web task failed its container health check in a loop |
| 16:52 | Root cause | ECS awsvpc sets `HOSTNAME` to `ip-10-40-…`, overriding the image's `HOSTNAME=0.0.0.0`; Next.js listened only on the ENI address, so the ALB check passed and the `127.0.0.1` container check failed. Fix: explicit `HOSTNAME=0.0.0.0` in the task definition (PR #15), applied locally with the same image tag |
| 17:01 | Services | api/worker/keycloak/web steady; ALB targets `web` + `kc` healthy; `/healthz` 200; realm discovery 200 |
| 16:56–17:01 | Keycloak admin access for test users | `admin_allowed_cidrs` failed: ALB allows ≤5 condition values per rule (1 host + 4 paths + CIDR) → paths collapsed to `/admin*`, `/realms/master*`, max 2 CIDRs (PR #15). Admin paths were opened for the session egress range `160.79.106.0/24` **twice**: 16:57:47–16:58:32 (allow rule present, but the token request 5 s after the apply still got 403 during ALB propagation, so no users were created) and 16:59:59–17:01:07 (users created);  two realm users with verified e-mail created via the admin REST API (passwords kept outside the repo); rule removed; `/admin*` and `/realms/master*` back to 403. During the in-place path change at ~16:58 the block rule did not apply for under a minute while ALB propagated it |
| 17:02 | `e2e/m0-smoke.mjs` against `https://app.kampely.my` | OIDC login (PKCE) via BFF; `__Host-adp_sid` HttpOnly/Secure/Lax, no JWT in cookies; nonce CSP; org + client created (money as micros); demo workflow worker → ADK (fake router) → human ack → succeeded; CSRF-less mutation 403; invite; member sees 0 clients; foreign org 404; placeholders render. **Logout: cookie not cleared** (fix PR #16); replaying the old session id → **401**, so the server-side session was destroyed |
| 17:05–17:06 | KMS probe tasks (api / worker task definitions, real task roles) | api: seal ok, `Decrypt` → AccessDenied. worker: open ok (plaintext matches), wrong AAD → `DecryptionError`, `GenerateDataKey` → AccessDenied, wrong encryption context → AccessDenied. CloudTrail on the credentials key: `GenerateDataKey` by `adpilot-staging-api-task`, `Decrypt` by `adpilot-staging-worker-task`, both with `adpilot:purpose=credential-dek` |
| 17:09–17:10 | Worker recovery | worker scaled to 0 and its task fully stopped; workflow started; 30 s later still unprocessed; worker scaled to 1; the new task processed it (~40 s); ack → succeeded; desired count back to 1 (no drift) |
| 17:12 | Observability | 7 log groups (KMS, 7 d / flow logs 30 d) with events; EMF namespace `ADPILOT/Queue` (11 metrics incl. `ActiveWorkers`, `StalledJobs`, `OldestQueuedJobAgeSeconds`); 18 alarms → SNS. `rds-memory` in ALARM since 14:08 (threshold 128 MiB, observed 64–84 MiB free, swap 138→216 MiB) — e-mails delivered |
| 17:12 | CloudTrail noise | 34 `GenerateDataKey` AccessDenied in 1 h on the **logs** KMS key from `*-exec` and `vpc-flow-logs` roles via `logs.amazonaws.com`; log events are written regardless. Not widened (see open items) |

| 17:16–17:21 | Destroy (same steps as `destroy-staging`, owner login) | deletion protection lifted on RDS + ALB (targeted), `terraform destroy`: **194 destroyed**, state empty |
| 17:25 | Account after destroy (AWS API) | no ECS cluster, RDS instance/snapshot, cache, ALB, NAT, EIP, VPC endpoint, ENI, EC2, ECR repo, secret, alarm or SNS topic. Kept: state bucket + state KMS key, hosted zone `kampely.my`, the default VPC. Two staging KMS keys pending deletion until 2026-12-22 (no charge). **One leftover**: `/aws/rds/instance/adpilot-staging/postgresql`, created by RDS outside Terraform, with no retention and no KMS. It was empty and deleted by hand; fixed in PR #17 (needs a bootstrap re-apply) |
| 17:27 | Budget while staging is down | the Terraform budget went with staging → account budget `adpilot-account-monthly` (40 USD, credits excluded, 50/80 % actual + 100 % forecast → alarm e-mail) created; month-to-date spend gross of credits 0.45 USD |

**Open items from window 1** (none critical):
* **RDS memory**: `db.t4g.micro` is tight for PostgreSQL + Keycloak + app (swap growing). Acceptable for a few-hour window. For longer M1 windows use `db_instance_class = "db.t4g.small"` (≈ +0.5 USD/day). The alarm threshold was deliberately not lowered.
* **Logs KMS AccessDenied**: find out whether CloudWatch Logs needs the caller to have `kms:GenerateDataKey` (with `kms:ViaService = logs.eu-central-1.amazonaws.com`) or whether this is a harmless fallback. Decide with evidence, not to quiet CloudTrail.
* **Logout cookie**: re-run the smoke test after PR #16 is deployed.
* **Stalled-job recovery on AWS** (worker killed mid-job): not exercised; needs a long-running test job.
* `plan-staging` CI job (plan role) has not run yet.
* PR #17 (managed RDS log group) needs owner review and a bootstrap re-apply before the next staging apply.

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

