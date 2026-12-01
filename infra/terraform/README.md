# ADPILOT — AWS infrastructure (Terraform)

**Status (2026-11-30): written and statically verified, NOT applied.** No AWS account access
has been configured, so nothing here has been planned against or deployed to AWS.

| Verified | Where | Not verified (needs AWS / GitHub admin) |
|---|---|---|
| `terraform fmt`, `validate` for every stack/module (Terraform 1.13.5, AWS 6.74, random 3.9) | local + CI | `terraform plan`/`apply` against an account |
| `terraform test` (offline, no providers): exact immutable OIDC subjects, plan/apply state split, plan role read-only, apply role cannot escalate, boundary has no IAM writes, every managed policy under IAM's 6,144-char limit (whitespace-stripped, as IAM counts) | local + CI (`terraform` workflow) | IAM Access Analyzer `validate-policy` (`scripts/validate-iam-policies.sh validate`) |
| `scripts/check-iam-scenarios.py`: 45 allow/deny cases (boundary removal/modification/versioning denied, CreateRole only with exact boundary + `/adpilot/staging/`, PassRole per role and service, plan-role S3 access) — **own evaluator, not AWS** | local + CI (`terraform` workflow) | `aws iam simulate-custom-policy` with the same cases |
| S3 operations of `terraform init` + `plan` (Terraform 1.13.5, S3 backend, `use_lockfile`): `ListObjectsV2 prefix=env:/`, `HeadObject`+`GetObject` state, `PutObject`/`GetObject`/`DeleteObject` lock — never a write/delete of the state object. Recorded against an S3 emulator (moto 5.2.6) | local, one-off | that AWS authorises exactly these with `state_plan` incl. SSE-KMS → **the plan role is NOT verified operational** |
| Trivy IaC scan: 0 open findings (2 documented exceptions) | local + CI | — |
| Database SQL as a non-superuser admin (RDS-like privileges) | local + CI | behaviour on real Amazon RDS |
| — | — | the OIDC `sub` GitHub really issues (run `oidc-subject-check`); branch protection and environment rules (GitHub settings are not readable from this repository's CI) |

Decisions: AWS, region **eu-central-1** (Q-14, ADR-0013); Keycloak retained for M1 (Q-01, ADR-0004).

```
infra/terraform/
├── bootstrap/            one-time, per account: state bucket (S3 + KMS), GitHub OIDC provider, CI roles
├── modules/
│   ├── network/              VPC, public/private/data subnets ×2 AZ, optional NAT, S3 endpoint, flow logs (tests/)
│   ├── ecs_service/          Fargate task definition + service, per-service IAM + log group
│   ├── github_oidc_subjects/ exact GitHub OIDC subjects (immutable format), wildcard-proof (tests/)
│   └── ci_iam_policies/      every CI IAM document as plain JSON values (tests/, Access Analyzer)
└── envs/staging/         the staging environment
```

## What staging contains

| Area | Resources | Notes |
|---|---|---|
| Network | VPC 10.40.0.0/16, 2 AZs, public/private/data tiers, S3 gateway endpoint, VPC flow logs (REJECT); **default `task_networking = "public"`: no NAT gateway**, ECS tasks in the public subnets with a public IPv4; `"nat"`: tasks in the private subnets behind 1 NAT gateway | Data tier has no internet route in either mode. Public mode: no security group admits internet traffic to a task (internet → ALB only); egress IPs are not fixed. |
| Edge | ALB (TLS 1.2/1.3 policy, HTTP→HTTPS, access logs), ACM certificate (DNS-validated), Route 53 `app.` and `auth.` records, WAF (IP reputation, known bad inputs, common rule set, 2000 req/5 min/IP) — **`enable_waf = false` by default in the low-cost staging profile**, required for production | The API is **not** routed on the ALB; the browser only talks to the BFF. Keycloak `/admin` and master realm blocked unless `admin_allowed_cidrs` is set. |
| Compute | ECS Fargate cluster; services `web` (0.25 vCPU/0.5 GB), `api` (0.25/0.5), `worker` (0.25/0.5), `keycloak` (0.5/1) — all on **Fargate Spot** (`fargate_spot`, worker always); one-off tasks `migrate` and `db-bootstrap`; Service Connect (`web → http://api:8000`) | Read-only root FS for web/api/worker/one-off tasks; deployment circuit breaker with rollback; ECS Exec off. |
| Data | RDS PostgreSQL 17 `db.t4g.micro` single-AZ, gp3 20→30 GB, SSL enforced, PITR 7 days, Performance Insights, deletion protection; ElastiCache **Valkey 8** `cache.t4g.micro`, TLS + AUTH | RDS master password managed by RDS in Secrets Manager. |
| Storage | S3 `assets` (versioned) and `raw` (30-day expiry), SSE-KMS, TLS-only, public access blocked; ECR repos (immutable tags, scan on push, KMS) | |
| Security | KMS keys `data` and `credentials` (rotation on); Secrets Manager for every credential; least-privilege IAM per service | API task role can only *encrypt* with the credentials key; worker can decrypt. |
| Observability | CloudWatch log groups per service (KMS, 7 days), RDS logs, Container Insights (off by default — cost), alarms (ALB 5xx, unhealthy targets, ECS CPU, RDS CPU/storage/memory, cache memory, **queue/workflow health**: oldest queued job age, queue depth, stalled jobs, failed jobs, workflow failures, job start latency p95, no active worker) → SNS (KMS) → e-mail, **account-wide** monthly AWS Budget (gross cost, credits not netted out; 40 USD default) | Queue metrics are CloudWatch EMF lines written by the worker (`ADPILOT/Queue`); thresholds are starting points for the staging load test. Traces (ADOT) are a follow-up; `ADP_OTEL_ENABLED=false` in staging for now. |
| CI/CD | GitHub OIDC roles — see "CI trust model" below | **No long-lived AWS access keys anywhere.** |
| App encryption | `ADP_KMS_PROVIDER=aws`, `ADP_KMS_CREDENTIALS_KEY_ID` = the `credentials` key ARN | Envelope encryption of stored credentials with AWS KMS (`AwsKmsKeyProvider`, encryption context `adpilot:purpose=credential-dek`). API: `GenerateDataKey` only; worker: `Decrypt` only; both conditioned on that context. Implemented and tested offline (moto); **not yet verified on real AWS**. The local dev key is refused outside local/ci. |

### Secrets never enter Terraform state
Generated credentials use Terraform **ephemeral** `random_password` values written through
**write-only** arguments (`secret_string_wo`, ElastiCache `auth_token_wo`). The RDS master password is
managed by RDS. AI provider keys (`<env>/ai-providers`) are created **empty** and are set by a human only
after Q-08 (AI data-processing review) is resolved.

### Rough cost (estimate from list prices, eu-central-1, low traffic — NOT verified against a bill)
**Default low-cost, disposable profile ≈ 95 USD/month ≈ 3.2 USD/day** while it exists:
ALB ~22 + its 2 public IPv4 ~7 · task public IPv4 ×4 ~15 · Fargate Spot ~16 · RDS `db.t4g.micro`
~14 + storage ~3 · Valkey `cache.t4g.micro` ~11 · Secrets Manager ~4 · KMS ~2 · CloudWatch ~4 ·
Route 53 zone ~0.5. Spot prices float, so Fargate can deviate.
The previous profile (NAT, WAF, on-demand, larger tasks, `db.t4g.small`, Container Insights) was
≈ 200–230 USD/month. With a ~100 USD AWS credit, staging is meant to **exist only for a verification
window and then be destroyed** (STAGING_READINESS.md §8). `desired_count = 0` saves only Fargate and
the task IPs (~30 USD/month); ALB, RDS and Valkey keep costing ~2 USD/day.

## CI trust model

| Role (bootstrap) | Trusted OIDC subject (exact `StringEquals`, never a wildcard) | Permissions |
|---|---|---|
| `adpilot-gha-terraform-plan` | `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/<trusted_branch>` | scoped read (`plan_read`, replaces `ReadOnlyAccess`) + state **read** + lock file only |
| `adpilot-gha-terraform-apply-staging` | `repo:OWNER@OWNER_ID/REPO@REPO_ID:environment:staging` | staging resources (two managed policies) + state read/write (no delete) + lock file |
| `adpilot-staging-gha-deploy` (staging stack) | same environment subject | push images, run migrate/bootstrap tasks, read their logs |

* **No pull request ever gets AWS credentials** — no role trusts a `pull_request` subject, and the
  `terraform` workflow runs the plan job only for `push` to `vars.TRUSTED_BRANCH`. PRs get fmt,
  validate, offline policy tests and the Trivy IaC scan.
* `claude/**` and every other branch are untrusted. `trusted_branch` has **no default** and rejects
  wildcards, `refs/` prefixes and `claude/` branches (module tests).
* The **environment subject does not contain the ref**. It is only as strong as the GitHub
  environment `staging`: required reviewers **and** deployment branches restricted to the trusted
  branch. The deploy workflow additionally refuses any other ref.
* **Deploys never apply unreviewed infrastructure changes**: `deploy-staging` first plans with the
  current image tags; any remaining diff is shown in the job summary and stops the run unless it is
  re-run with `apply_infra_changes=true`.
* **Escalation guards on the apply role**: roles it creates must live under `/adpilot/staging/` and
  carry the boundary `adpilot-staging-boundary` (no IAM writes, staging-scoped data access,
  PassRole only to ECS tasks); it cannot remove boundaries, attach anything but
  `AmazonECSTaskExecutionRolePolicy`, modify bootstrap roles/policies/OIDC provider, or administer
  the state bucket/state key. Residual risk (accepted, reviewed changes only): a merged + approved
  change could create a `/adpilot/staging/` role with a broad trust policy; its power is capped by
  the boundary.
* **State encryption and the KMS condition:** the CI roles may use the state key only via S3 and
  only when `kms:EncryptionContext:aws:s3:arn` is an object under `staging/`. This requires the
  state bucket **without an S3 Bucket Key** — with one, S3 uses the *bucket* ARN as encryption
  context and every state read/write would be denied (AWS S3 user guide, "Encryption context").
  `bootstrap/main.tf` therefore sets `bucket_key_enabled = false`; `check-iam-scenarios.py` fails
  if that changes.
* Repository identity uses numeric ids (owner `271151704`, repository `1477607508`): GitHub uses the
  immutable subject format for repositories created after 2026-07-15 (this one: 2026-11-30).
  Confirm with `oidc-subject-check` before bootstrap; set `github_subject_format = "legacy"` only if
  the issued `sub` says so.

## Before bootstrap (GitHub owner — this session cannot change these settings)
Run `scripts/github-staging-foundation.sh` with your own admin `gh` login; every step is listed in
[STAGING_READINESS.md](STAGING_READINESS.md) §3 A / §4 with its exact payload (`show`).

1. `check <sha>` / `create-main <sha>`: create `main` at a commit whose 9 required checks are green
   and make it the default branch. `claude/*` branches stay untouched and are never trusted.
2. `protect-main`: ruleset on `main` — pull request required (**0 approvals**, so a single maintainer
   can merge), required checks `backend`, `frontend`, `e2e`, `security`, `workflow-lint`,
   `images (backend|web|keycloak)`, `static` (from the GitHub Actions app only), branch up to date,
   no force push, no deletion, no bypass. (`terraform` has no path filter any more, so `static` can
   be required.)
3. `staging-env`: environment **`staging`** — required reviewer = owner, *prevent self-review*
   **off** (otherwise a sole maintainer could never deploy; the approval is still an explicit manual
   step), deployment branches = `main` only, no secrets.
4. `trusted-branch`: repository variable `TRUSTED_BRANCH=main`. Until then every job with
   `id-token: write` is skipped (`scripts/check-workflow-trust.py` enforces the gate in CI).
5. Actions → **oidc-subject-check** on `main`; the printed `sub` values must equal
   STAGING_READINESS.md §2.
6. Render and validate the IAM documents with an admin session (read-only API):
   `scripts/validate-iam-policies.sh render <account> adpilot-tfstate-<account> <zone-id|-> main` then
   `scripts/validate-iam-policies.sh validate` — must report no ERROR/SECURITY_WARNING.

## Prerequisites
* An AWS account dedicated to staging (separate from production), admin access for the one-time bootstrap.
* **Bootstrap does not need a domain.** A public Route 53 hosted zone for the staging domain
  (e.g. `staging.<your-domain>`) is needed only before the **staging** plan/deploy — see
  "Adding the staging domain later" below.
* Terraform ≥ 1.11 (1.13.5 used for verification), AWS CLI v2.
* GitHub repository admin rights (environments, variables).

## One-time setup

### 1. Bootstrap the account (local admin credentials, once)
The bootstrap state lives in the bucket bootstrap creates (`bootstrap/terraform.tfstate`). The very
first run therefore starts with a **local** state via a git-ignored override file and migrates it
straight after the apply — never leave bootstrap state only on a laptop or in a temporary container.
```bash
cd infra/terraform/bootstrap
cp terraform.tfvars.example terraform.tfvars   # state bucket, trusted_branch (zone id optional)
printf 'terraform {\n  backend "local" {}\n}\n' > first_run_override.tf   # git-ignored
terraform init
terraform plan -out tfplan            # review: only creates on a fresh account
terraform apply tfplan
rm first_run_override.tf
cp backend.hcl.example backend.hcl    # set the real bucket name
terraform init -migrate-state -backend-config=backend.hcl   # answer "yes": local -> S3
terraform plan                        # must report: No changes
rm -f terraform.tfstate terraform.tfstate.backup             # only after the plan above is clean
```
Every later bootstrap run: `terraform init -backend-config=backend.hcl` and plan/apply as usual.
The CI roles cannot read `bootstrap/` (their S3 and KMS permissions are limited to `staging/`).

### 1a. Adding the staging domain later (before any staging plan)
Bootstrap without `staging_route53_zone_id` gives the CI roles **no Route 53 permission at all** (never
a wildcard zone). Once a domain exists and its public hosted zone is delegated:
1. set `staging_route53_zone_id = "<bare zone id>"` in `bootstrap/terraform.tfvars`;
2. `terraform plan` in `bootstrap` — the only expected change is one `Route53StagingZone` statement
   added to `adpilot-terraform-plan-read` (read on that zone) and to
   `adpilot-terraform-apply-staging-resources` (read + `ChangeResourceRecordSets` on that zone);
3. review and approve the apply.

The **staging** stack keeps `domain_name` and `route53_zone_id` mandatory and validated (no default,
empty or wildcard values rejected): staging cannot be planned or deployed before DNS is configured.

### 2. Configure GitHub
* Environment **`staging`** and branch protection as in "Before bootstrap".
* Repository variables (Settings → Variables → Actions): `AWS_ACCOUNT_ID`, `TF_STATE_BUCKET`,
  `AWS_TERRAFORM_PLAN_ROLE_ARN`, `AWS_TERRAFORM_APPLY_ROLE_ARN`, `STAGING_DOMAIN`,
  `STAGING_ROUTE53_ZONE_ID`, `STAGING_ALARM_EMAIL`, `TRUSTED_BRANCH`; after step 3 also `AWS_DEPLOY_ROLE_ARN`.
  None of these are secrets.

### 3. Create staging infrastructure (services start at 0 tasks)
```bash
cd infra/terraform/envs/staging
cp backend.hcl.example backend.hcl        # fill in the bucket name
cp terraform.tfvars.example terraform.tfvars
terraform init -backend-config=backend.hcl
terraform plan  -var desired_count=0 -out tfplan
terraform apply tfplan
```
Takes ~15–20 minutes (RDS, ACM validation). Set `AWS_DEPLOY_ROLE_ARN` from the `deploy_role_arn` output.

### 4. First deploy
Run **Actions → deploy-staging** with `run_db_bootstrap = true`. It builds and pushes images, runs the
`db-bootstrap` task (roles, database, Keycloak DB, password sync) and the `migrate` task, then rolls out
the services and smoke-checks `https://app.<domain>/healthz` and the Keycloak realm.
Afterwards set `desired_count` back to 1 (default) — the deploy workflow already applies with the default.

### 5. Create the first staging users
The staging realm has **no users** (none are baked into images). Create them in the Keycloak admin
console from an allow-listed IP (`admin_allowed_cidrs`), with the admin password from Secrets Manager
`adpilot-staging/keycloak-admin`.

## Routine operations
* **Deploy:** Actions → deploy-staging (reviewed). Phase 1 registers the new migration task and runs it;
  phase 2 rolls out the new app images. Schema changes must follow expand → migrate → contract
  (DATABASE_ARCHITECTURE.md §7) because old app tasks run against the new schema during rollout.
* **Terraform checks:** `terraform` workflow — fmt, validate, offline policy tests, Trivy IaC scan on
  every PR/push; `plan` (AWS) only on pushes to the trusted branch, never on PRs.
* **Rotate generated secrets:** bump `secrets_version`, apply, then run deploy-staging with
  `run_db_bootstrap = true` (re-syncs PostgreSQL role passwords) — services pick up new values on rollout.
* **Set AI provider keys (only after Q-08):**
  `aws secretsmanager put-secret-value --secret-id adpilot-staging/ai-providers --secret-string '{"openai_api_key":"…","gemini_api_key":"…"}'`
* **Pause spend:** `terraform apply -var desired_count=0`.

## Destroy staging
**Actions → destroy-staging**, input `destroy staging`, approve the `staging` environment. It refuses
unless `disposable = true`, lifts deletion protection on RDS + ALB in a targeted apply, runs
`terraform destroy` and checks that the state is empty. With `disposable = true` (default) the
destroy is complete: no RDS final snapshot, S3 buckets and ECR repositories are emptied, secrets are
deleted without a recovery window (a re-created staging can reuse the names at once), KMS keys enter
the 7-day minimum pending-deletion window (no charge while pending). Re-create later with the normal
first-apply path (§3–4 above). The bootstrap stack (state bucket, OIDC, CI roles; ~1 USD/month) has
`prevent_destroy` and is intentionally not part of this.

With `disposable = false` destroy by hand: `terraform apply -var deletion_protection=false`, then
`terraform destroy`; RDS then writes `adpilot-staging-final`, secrets keep a 7-day and KMS keys a
30-day window, and non-empty buckets/repositories must be emptied first.

## Known gaps and things to verify on first apply
* Nothing has been applied — expect first-apply fixes (e.g. service quotas, ACM validation timing).
* `db-bootstrap` is tested locally as a non-superuser admin; RDS-specific behaviour (e.g. `rds.force_ssl`,
  role grants on PG 17 in RDS) is verified only on first run.
* The apply role is scoped to the services in use, to `/adpilot/staging/` roles with the boundary and
  to the staging region; tighten it further with IAM Access Analyzer policy generation from CloudTrail
  after the first successful apply. The plan role's read list (`plan_read`) is derived from the
  resources in `envs/staging`; a first real `terraform plan` may reveal a missing read action — add the
  exact action, never a broad managed policy.
* `ListBucket` on the state bucket allows prefixes `staging/*` and `env:/*` (workspace listing);
  confirm on the first real `init`.
* No interface VPC endpoints (cost); AWS API traffic leaves via the tasks' public IPs (default) or the NAT.
* Low-cost profile trade-offs (staging only, no real data): tasks have public IPs (security groups
  are the only inbound control), no WAF, everything on Fargate Spot (brief interruptions), single
  small RDS/Valkey nodes. Production must use `task_networking = "nat"`, `enable_waf = true`,
  on-demand Fargate, `disposable = false`.
* Production needs: Multi-AZ RDS, ≥2 tasks per service, one NAT per AZ, Keycloak hosting decision
  (Q-01, before launch), traces (ADOT), backup copies to a second region, separate AWS account.
* `deploy-staging.yml` has never run (it requires the AWS setup above).
