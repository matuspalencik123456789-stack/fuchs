variable "account_id" {
  type = string
}

variable "partition" {
  type    = string
  default = "aws"
}

variable "region" {
  type = string
}

variable "oidc_provider_arn" {
  type = string
}

variable "branch_subject" {
  description = "Exact OIDC sub of the trusted protected branch (modules/github_oidc_subjects)."
  type        = string
  validation {
    condition     = !strcontains(var.branch_subject, "*") && strcontains(var.branch_subject, ":ref:refs/heads/")
    error_message = "branch_subject must be one exact branch subject."
  }
}

variable "environment_subject" {
  type = string
  validation {
    condition     = !strcontains(var.environment_subject, "*") && strcontains(var.environment_subject, ":environment:")
    error_message = "environment_subject must be one exact environment subject."
  }
}

variable "state_bucket_name" {
  type = string
}

variable "staging_state_key" {
  type = string
}

variable "state_kms_key_arn" {
  type = string
}

variable "staging_route53_zone_id" {
  description = "Staging public hosted zone id, or \"\" while no domain exists (then the CI roles get no Route 53 permissions at all)."
  type        = string
  default     = ""
  nullable    = false
  validation {
    # A bare hosted-zone id only: no wildcard, ARN, "hostedzone/" prefix or other characters.
    condition     = var.staging_route53_zone_id == "" || can(regex("^Z[A-Z0-9]{3,31}$", var.staging_route53_zone_id))
    error_message = "staging_route53_zone_id must be \"\" or a bare Route 53 hosted zone id such as Z0123456789ABCDEFGHIJ."
  }
}

variable "boundary_name" {
  type    = string
  default = "adpilot-staging-boundary"
}
