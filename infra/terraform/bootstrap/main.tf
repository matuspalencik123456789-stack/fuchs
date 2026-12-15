data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

module "github_subjects" {
  source         = "../modules/github_oidc_subjects"
  owner          = var.github_owner
  owner_id       = var.github_owner_id
  repository     = var.github_repository_name
  repository_id  = var.github_repository_id
  subject_format = var.github_subject_format
  trusted_branch = var.trusted_branch
  environment    = var.staging_environment
}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  oidc_host  = "token.actions.githubusercontent.com"
  oidc_arn = var.create_github_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : (
    "arn:${local.partition}:iam::${local.account_id}:oidc-provider/${local.oidc_host}"
  )
  boundary_name = "adpilot-staging-boundary"
}

module "policies" {
  source                  = "../modules/ci_iam_policies"
  account_id              = local.account_id
  partition               = local.partition
  region                  = var.region
  oidc_provider_arn       = local.oidc_arn
  branch_subject          = module.github_subjects.branch_subject
  environment_subject     = module.github_subjects.environment_subject
  state_bucket_name       = var.state_bucket_name
  staging_state_key       = var.staging_state_key
  state_kms_key_arn       = aws_kms_key.state.arn
  staging_route53_zone_id = var.staging_route53_zone_id
  boundary_name           = local.boundary_name
}

# =============================================================== state storage
resource "aws_kms_key" "state" {
  description             = "ADPILOT Terraform state encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "state" {
  name          = "alias/adpilot-terraform-state"
  target_key_id = aws_kms_key.state.key_id
}

resource "aws_s3_bucket" "state" {
  bucket = var.state_bucket_name
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.state.arn
    }
    # Deliberately OFF: with an S3 Bucket Key the KMS encryption context is the BUCKET ARN,
    # which would break the CI roles' `kms:EncryptionContext:aws:s3:arn = <bucket>/staging/*`
    # condition (AWS S3 user guide, "Encryption context"). The state bucket has few requests,
    # so the Bucket Key's KMS-cost saving is negligible; per-prefix scoping is worth more.
    bucket_key_enabled = false
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    id     = "expire-old-state-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_state_version_days
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = module.policies.state_bucket
}

# ========================================================= GitHub Actions OIDC
resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_github_oidc_provider ? 1 : 0
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
  # AWS validates GitHub's certificate chain itself; thumbprints are kept for API compatibility.
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1", "1c58a3a8518e8759bf075b76b750d4f2df264fcd"]
}

# ======================================================================== roles
resource "aws_iam_policy" "staging_boundary" {
  name        = local.boundary_name
  path        = "/adpilot/"
  description = "Maximum permissions for IAM roles created by the ADPILOT staging stack"
  policy      = module.policies.staging_boundary
}

resource "aws_iam_policy" "state_plan" {
  name   = "adpilot-terraform-state-plan"
  path   = "/adpilot/"
  policy = module.policies.state_plan
}

resource "aws_iam_policy" "state_apply" {
  name   = "adpilot-terraform-state-apply"
  path   = "/adpilot/"
  policy = module.policies.state_apply
}

resource "aws_iam_policy" "plan_read" {
  name   = "adpilot-terraform-plan-read"
  path   = "/adpilot/"
  policy = module.policies.plan_read
}

# Two documents: a single one would exceed IAM's 6,144-character managed-policy limit
# (asserted in ../modules/ci_iam_policies/tests).
resource "aws_iam_policy" "apply_staging" {
  for_each = {
    resources          = module.policies.apply_resources
    iam-and-guardrails = module.policies.apply_iam_and_guardrails
  }
  name   = "adpilot-terraform-apply-staging-${each.key}"
  path   = "/adpilot/"
  policy = each.value
}

resource "aws_iam_role" "terraform_plan" {
  name                 = "adpilot-gha-terraform-plan"
  path                 = "/adpilot/"
  assume_role_policy   = module.policies.trust_plan
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "plan" {
  for_each   = { read = aws_iam_policy.plan_read.arn, state = aws_iam_policy.state_plan.arn }
  role       = aws_iam_role.terraform_plan.name
  policy_arn = each.value
}

resource "aws_iam_role" "terraform_apply_staging" {
  name                 = "adpilot-gha-terraform-apply-staging"
  path                 = "/adpilot/"
  assume_role_policy   = module.policies.trust_apply
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "apply" {
  for_each = {
    resources          = aws_iam_policy.apply_staging["resources"].arn
    iam-and-guardrails = aws_iam_policy.apply_staging["iam-and-guardrails"].arn
    state              = aws_iam_policy.state_apply.arn
  }
  role       = aws_iam_role.terraform_apply_staging.name
  policy_arn = each.value
}
