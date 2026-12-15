variable "aws_account_id" {
  description = "Guard rail: Terraform refuses to run against any other account."
  type        = string
}

variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "environment" {
  type    = string
  default = "staging"
}

# GitHub identity for the OIDC trust of the deploy role (see ../../modules/github_oidc_subjects).
# Numeric ids make the subject immutable (repo/owner renames cannot be re-registered by others).
variable "github_owner" {
  type    = string
  default = "matuspalencik123456789-stack"
}

variable "github_owner_id" {
  type    = string
  default = "271151704"
}

variable "github_repository_name" {
  type    = string
  default = "fuchs"
}

variable "github_repository_id" {
  type    = string
  default = "1477607508"
}

variable "github_subject_format" {
  description = "\"immutable\" (repositories created after 2026-07-15) or \"legacy\"; must match the token GitHub actually issues."
  type        = string
  default     = "immutable"
}

variable "trusted_branch" {
  description = "The single protected branch allowed to deploy (no default: must be chosen deliberately, see README)."
  type        = string
}

# Both REQUIRED (no default, empty rejected): staging cannot be planned or deployed without a
# real, publicly delegated domain and its hosted zone. (Bootstrap, by contrast, works without one.)
variable "domain_name" {
  description = "Base domain for staging; app.<domain> and auth.<domain> are created."
  type        = string
  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.domain_name))
    error_message = "domain_name must be a real lower-case DNS name such as staging.example.com."
  }
}

variable "route53_zone_id" {
  description = "Public hosted zone that contains domain_name (for ACM validation and records)."
  type        = string
  validation {
    condition     = can(regex("^Z[A-Z0-9]{3,31}$", var.route53_zone_id))
    error_message = "route53_zone_id must be the bare id of the real public hosted zone (e.g. Z0123456789ABCDEFGHIJ)."
  }
}

variable "app_image_tag" {
  description = "Image tag (git SHA) for api, worker and web."
  type        = string
  default     = "bootstrap"
}

variable "migrate_image_tag" {
  description = "Backend image tag used by the migration task (set ahead of app_image_tag during deploys)."
  type        = string
  default     = null
}

variable "keycloak_image_tag" {
  type    = string
  default = "bootstrap"
}

variable "desired_count" {
  description = "Tasks per long-running service. 0 = everything stopped (cost saving)."
  type        = number
  default     = 1
}

variable "cpu_architecture" {
  type    = string
  default = "X86_64"
}

# ------------------------------------------------------------------ cost profile
# Defaults = the low-cost, DISPOSABLE staging profile (AWS credit budget ~100 USD in total):
# run it for a verification window, then `terraform destroy`. See STAGING_READINESS.md §8.
variable "task_networking" {
  description = <<-EOT
    public = ECS tasks in the public subnets with a public IPv4 and NO NAT gateway (cheapest,
             ~25-30 USD/month less). Inbound stays security-group-only (ALB / tier-to-tier);
             RDS and Valkey stay in the data subnets without any internet route.
    nat    = tasks in the private subnets behind one NAT gateway (production posture).
  EOT
  type        = string
  default     = "public"
  validation {
    condition     = contains(["public", "nat"], var.task_networking)
    error_message = "task_networking must be \"public\" or \"nat\"."
  }
}

variable "fargate_spot" {
  description = "Run web, api and Keycloak on FARGATE_SPOT (~70 % cheaper; staging tolerates interruptions). The worker always uses Spot."
  type        = bool
  default     = true
}

variable "disposable" {
  description = <<-EOT
    true = the environment can be destroyed and re-created cleanly: no RDS final snapshot,
    non-empty S3 buckets / ECR repositories are deleted, secrets are deleted without a recovery
    window (names are reusable at once), KMS keys use the 7-day minimum deletion window.
    Only for staging WITHOUT real customer data (AI data policy Q-08). Must be false for any
    environment that holds data worth keeping.
  EOT
  type        = bool
  default     = true
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_allocated_storage_gb" {
  type    = number
  default = 20
}

variable "db_max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling (caps the worst-case storage bill)."
  type        = number
  default     = 30
}

variable "db_multi_az" {
  description = "false for staging (cost); production must be true."
  type        = bool
  default     = false
}

variable "db_backup_retention_days" {
  description = <<-EOT
    Automated backup (PITR) retention. 1 day in staging: the AWS Free account plan rejects more
    (CreateDBInstance -> FreeTierRestrictionError "backup retention period exceeds the maximum
    available to free tier customers", observed 2026-12-15). Production (own account, paid plan)
    must use >= 7.
  EOT
  type        = number
  default     = 1
  validation {
    condition     = var.db_backup_retention_days >= 1
    error_message = "Automated backups must stay enabled (>= 1 day)."
  }
}

variable "deletion_protection" {
  description = "Protects RDS and the ALB. Stays on even in the disposable profile: tearing staging down is a deliberate two-step act (destroy-staging workflow: apply with false, then destroy)."
  type        = bool
  default     = true
}

variable "cache_node_type" {
  type    = string
  default = "cache.t4g.micro"
}

variable "secrets_version" {
  description = "Bump to rotate every generated secret (DB app roles, Redis, Keycloak, session key)."
  type        = number
  default     = 1
}

variable "admin_allowed_cidrs" {
  description = "CIDRs allowed to reach the Keycloak admin console. Empty = admin console blocked at the ALB."
  type        = list(string)
  default     = []

  validation {
    # ALB listener rules accept at most 5 condition values (1 host + 2 paths + CIDRs).
    condition     = length(var.admin_allowed_cidrs) <= 2
    error_message = "At most 2 CIDRs fit in the ALB admin allow rule."
  }
}

variable "enable_waf" {
  description = "AWS WAF on the ALB (~10 USD/month + requests). Off in the low-cost staging profile; on for production."
  type        = bool
  default     = false
}

variable "container_insights" {
  description = "ECS Container Insights: disabled | enabled | enhanced (cost increases left to right)."
  type        = string
  default     = "disabled"
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "alarm_email" {
  description = "Optional e-mail subscribed to alarms and budget notifications (confirm the subscription mail)."
  type        = string
  default     = ""
}

variable "monthly_budget_usd" {
  description = "Account-wide monthly budget (gross cost, credits NOT netted out) with alerts to alarm_email."
  type        = number
  default     = 40
}
