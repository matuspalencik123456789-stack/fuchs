variable "region" {
  type    = string
  default = "eu-central-1"
}

# ---- GitHub identity (immutable OIDC subjects; see modules/github_oidc_subjects) ----
variable "github_owner" {
  type    = string
  default = "matuspalencik123456789-stack"
}

variable "github_owner_id" {
  description = "Numeric owner ID (GET /repos/{owner}/{repo} → owner.id). Verified 2026-11-30: 271151704."
  type        = string
  default     = "271151704"
}

variable "github_repository_name" {
  type    = string
  default = "fuchs"
}

variable "github_repository_id" {
  description = "Numeric repository ID (GET /repos/{owner}/{repo} → id). Verified 2026-11-30: 1477607508."
  type        = string
  default     = "1477607508"
}

variable "github_subject_format" {
  description = "immutable (repositories created after 2026-07-15, incl. this one) or legacy. Must match the repository's OIDC subject configuration."
  type        = string
  default     = "immutable"
}

variable "trusted_branch" {
  description = "The ONE protected branch whose pushes may run an AWS-backed `terraform plan`. No default on purpose: set it to the protected default branch (e.g. main) after creating it."
  type        = string
}

variable "staging_environment" {
  description = "GitHub environment (required reviewers + deployment branch restriction) for apply/deploy."
  type        = string
  default     = "staging"
}

# ---- state ----
variable "state_bucket_name" {
  description = "Globally unique S3 bucket for Terraform state (e.g. adpilot-tfstate-<account-id>)."
  type        = string
  validation {
    condition     = startswith(var.state_bucket_name, "adpilot-tfstate-")
    error_message = "Use the adpilot-tfstate- prefix (the staging apply role is denied on it by name pattern)."
  }
}

variable "staging_state_key" {
  type    = string
  default = "staging/terraform.tfstate"
}

variable "staging_route53_zone_id" {
  description = <<-EOT
    Staging public hosted zone id. Optional: leave "" while no domain exists — the CI plan/apply
    roles then get NO Route 53 permissions (never a wildcard). Set it once the delegated zone
    exists and re-apply bootstrap to grant read (plan) / record changes (apply) on exactly that zone.
  EOT
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition     = var.staging_route53_zone_id == "" || can(regex("^Z[A-Z0-9]{3,31}$", var.staging_route53_zone_id))
    error_message = "staging_route53_zone_id must be \"\" or a bare Route 53 hosted zone id such as Z0123456789ABCDEFGHIJ."
  }
}

variable "create_github_oidc_provider" {
  description = "Set false if the account already has the token.actions.githubusercontent.com OIDC provider."
  type        = bool
  default     = true
}

variable "noncurrent_state_version_days" {
  type    = number
  default = 90
}
