data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name       = "adpilot-${var.environment}"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  app_host   = "app.${var.domain_name}"
  auth_host  = "auth.${var.domain_name}"
  app_url    = "https://${local.app_host}"
  issuer     = "https://${local.auth_host}/realms/adpilot"

  migrate_image_tag = coalesce(var.migrate_image_tag, var.app_image_tag)

  # Every role this stack creates lives under this path and carries the bootstrap boundary;
  # the apply role is only allowed to create/modify roles that satisfy both.
  iam_path                 = "/adpilot/${var.environment}/"
  permissions_boundary_arn = data.aws_iam_policy.staging_boundary.arn

  tags = {
    Project     = "adpilot"
    Environment = var.environment
    ManagedBy   = "terraform"
    Repository  = "${var.github_owner}/${var.github_repository_name}"
    CostCenter  = "adpilot-${var.environment}"
  }
}

# Fails the plan early if ../../bootstrap has not been applied.
data "aws_iam_policy" "staging_boundary" {
  arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/adpilot/adpilot-${var.environment}-boundary"
}
