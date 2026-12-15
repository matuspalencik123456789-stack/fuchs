variable "owner" {
  type = string
  validation {
    condition     = can(regex("^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", var.owner))
    error_message = "owner must be a GitHub user/organization login."
  }
}

variable "owner_id" {
  description = "Numeric GitHub owner ID (GET /repos/{owner}/{repo} → owner.id)."
  type        = string
  validation {
    condition     = can(regex("^[0-9]+$", var.owner_id))
    error_message = "owner_id must be numeric."
  }
}

variable "repository" {
  type = string
  validation {
    condition     = can(regex("^[A-Za-z0-9._-]+$", var.repository))
    error_message = "repository must be a bare repository name."
  }
}

variable "repository_id" {
  description = "Numeric GitHub repository ID (GET /repos/{owner}/{repo} → id)."
  type        = string
  validation {
    condition     = can(regex("^[0-9]+$", var.repository_id))
    error_message = "repository_id must be numeric."
  }
}

variable "subject_format" {
  type    = string
  default = "immutable"
  validation {
    condition     = contains(["immutable", "legacy"], var.subject_format)
    error_message = "subject_format must be immutable or legacy."
  }
}

variable "trusted_branch" {
  description = "The single protected branch allowed to assume AWS roles outside an environment (Terraform plan)."
  type        = string
  validation {
    # One explicit branch: no wildcards, no agent/feature branches, no refs/ prefix.
    condition = (
      can(regex("^[A-Za-z0-9._/-]+$", var.trusted_branch))
      && !can(regex("[*?\\[]", var.trusted_branch))
      && !startswith(var.trusted_branch, "claude/")
      && !startswith(var.trusted_branch, "refs/")
      && length(var.trusted_branch) <= 100
    )
    error_message = "trusted_branch must be one explicit protected branch name (no wildcards, not claude/*, no refs/ prefix)."
  }
}

variable "environment" {
  description = "GitHub environment whose jobs may assume the apply/deploy roles."
  type        = string
  default     = "staging"
  validation {
    condition     = can(regex("^[A-Za-z0-9._-]+$", var.environment))
    error_message = "environment must be a plain GitHub environment name."
  }
}
