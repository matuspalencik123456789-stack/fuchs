# GitHub Actions OIDC `sub` claims for this repository (no providers, no AWS calls).
#
# Repositories created after 2026-07-15 use GitHub's IMMUTABLE default subject format,
# which embeds owner and repository IDs:
#   repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/BRANCH
#   repo:OWNER@OWNER_ID/REPO@REPO_ID:environment:ENVIRONMENT
# Source: https://docs.github.com/en/actions/reference/security/oidc ("Immutable subject claims").
# `legacy` exists only for repositories that kept the old format; this repository was
# created 2026-11-30, so `immutable` is the default.

locals {
  repo_segment = var.subject_format == "immutable" ? (
    "repo:${var.owner}@${var.owner_id}/${var.repository}@${var.repository_id}"
    ) : (
    "repo:${var.owner}/${var.repository}"
  )
  # GitHub escapes ':' inside claim values as %3A.
  branch_subject      = "${local.repo_segment}:ref:refs/heads/${replace(var.trusted_branch, ":", "%3A")}"
  environment_subject = "${local.repo_segment}:environment:${replace(var.environment, ":", "%3A")}"
}
