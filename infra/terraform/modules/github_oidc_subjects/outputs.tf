output "repo_segment" {
  value = local.repo_segment
}

output "branch_subject" {
  description = "sub claim of jobs on the trusted branch that do NOT use an environment."
  value       = local.branch_subject
}

output "environment_subject" {
  description = "sub claim of jobs bound to the GitHub environment (the ref is not part of it)."
  value       = local.environment_subject
}
