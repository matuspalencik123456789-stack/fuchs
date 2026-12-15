output "state_bucket" {
  value = aws_s3_bucket.state.id
}

output "state_kms_key_arn" {
  value = aws_kms_key.state.arn
}

output "github_oidc_provider_arn" {
  value = local.oidc_arn
}

output "github_subjects" {
  description = "Exact OIDC subjects trusted by the roles (compare with a live token's `sub`)."
  value = {
    plan_branch       = module.github_subjects.branch_subject
    apply_environment = module.github_subjects.environment_subject
  }
}

output "terraform_plan_role_arn" {
  value = aws_iam_role.terraform_plan.arn
}

output "terraform_apply_staging_role_arn" {
  value = aws_iam_role.terraform_apply_staging.arn
}

output "staging_permissions_boundary_arn" {
  value = aws_iam_policy.staging_boundary.arn
}

output "policy_documents" {
  description = "Rendered IAM documents (input for scripts/validate-iam-policies.sh / IAM Access Analyzer)."
  value = {
    trust_plan       = module.policies.trust_plan
    trust_apply      = module.policies.trust_apply
    state_plan       = module.policies.state_plan
    state_apply      = module.policies.state_apply
    plan_read        = module.policies.plan_read
    apply_resources  = module.policies.apply_resources
    apply_iam        = module.policies.apply_iam_and_guardrails
    staging_boundary = module.policies.staging_boundary
    state_bucket     = module.policies.state_bucket
  }
}
