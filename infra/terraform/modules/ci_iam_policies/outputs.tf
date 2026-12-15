output "trust_plan" {
  value = jsonencode(local.trust.plan)
}

output "trust_apply" {
  value = jsonencode(local.trust.apply)
}

output "state_bucket" {
  value = local.policies.state_bucket
}

output "state_plan" {
  value = local.policies.state_plan
}

output "state_apply" {
  value = local.policies.state_apply
}

output "plan_read" {
  value = local.policies.plan_read
}

output "apply_resources" {
  value = local.apply_policies.resources
}

output "apply_iam_and_guardrails" {
  value = local.apply_policies.iam_and_guardrails
}

output "apply" {
  description = "Both apply documents merged (for assertions only; never attached as one policy)."
  value = jsonencode({
    Version   = "2012-10-17"
    Statement = local.apply_statements
  })
}

output "managed_policy_sizes" {
  description = "Characters excluding whitespace, as IAM counts them (limit 6,144 per managed policy)."
  value = { for k, v in {
    state_plan               = local.policies.state_plan, state_apply = local.policies.state_apply, plan_read = local.policies.plan_read,
    staging_boundary         = local.policies.staging_boundary, apply_resources = local.apply_policies.resources,
    apply_iam_and_guardrails = local.apply_policies.iam_and_guardrails
  } : k => length(replace(v, "/\\s/", "")) }
}

output "staging_boundary" {
  value = local.policies.staging_boundary
}

output "boundary_arn" {
  value = local.boundary_arn
}
