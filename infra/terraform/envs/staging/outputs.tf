output "app_url" {
  value = local.app_url
}

output "auth_url" {
  value = "https://${local.auth_host}"
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "app_image_tag" {
  description = "Currently configured app image tag (used by the deploy workflow)."
  value       = var.app_image_tag
}

output "keycloak_image_tag" {
  value = var.keycloak_image_tag
}

output "one_off_tasks" {
  description = "Families + network config for `aws ecs run-task`."
  value = {
    migrate          = module.migrate.task_definition_family
    db_bootstrap     = module.db_bootstrap.task_definition_family
    subnets          = local.common.subnet_ids
    security_groups  = [local.sg["jobs"]]
    assign_public_ip = local.common.assign_public_ip ? "ENABLED" : "DISABLED"
  }
}

output "deploy_role_arn" {
  value = aws_iam_role.deploy.arn
}

output "nat_egress_ips" {
  description = "Fixed egress IPs (empty with task_networking = \"public\": tasks then egress from changing public IPs)."
  value       = module.network.nat_public_ips
}

output "manual_secrets" {
  description = "Secrets whose values are set by humans (never by Terraform)."
  value       = { for k in local.manual_secrets : k => aws_secretsmanager_secret.this[k].arn }
}
