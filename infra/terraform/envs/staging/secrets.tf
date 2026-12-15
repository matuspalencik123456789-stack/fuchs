# Generated secrets are EPHEMERAL: generated during apply, written to Secrets Manager (and
# to ElastiCache) through write-only arguments, and never stored in Terraform state.
# Bump var.secrets_version to rotate; then re-run the db-bootstrap task so PostgreSQL
# role passwords match (README "Rotate secrets").
ephemeral "random_password" "db_app" {
  length  = 40
  special = false
}

ephemeral "random_password" "db_migrator" {
  length  = 40
  special = false
}

ephemeral "random_password" "db_ops" {
  length  = 40
  special = false
}

ephemeral "random_password" "keycloak_db" {
  length  = 40
  special = false
}

ephemeral "random_password" "keycloak_admin" {
  length  = 32
  special = false
}

ephemeral "random_password" "keycloak_web_client" {
  length  = 48
  special = false
}

ephemeral "random_password" "web_session" {
  length  = 32 # base64-encoded below → exactly 32 bytes for AES-256-GCM
  special = false
}

ephemeral "random_password" "redis" {
  length  = 64
  special = false
}

locals {
  generated_secrets = ["db-app", "db-migrator", "db-ops", "keycloak-db", "keycloak-admin", "keycloak-web-client",
  "web-session", "redis"]
  # Values set by humans out of band (aws secretsmanager put-secret-value), never by Terraform.
  # AI provider keys stay unset until Q-08 (AI data processing terms) is resolved.
  manual_secrets = ["ai-providers"]
  db_host        = aws_db_instance.this.address
  redis_host     = aws_elasticache_replication_group.this.primary_endpoint_address
}

resource "aws_secretsmanager_secret" "this" {
  for_each   = toset(concat(local.generated_secrets, local.manual_secrets))
  name       = "${local.name}/${each.key}"
  kms_key_id = aws_kms_key.data.arn
  # 0 = deleted immediately on destroy, so a re-created disposable staging can reuse the names.
  recovery_window_in_days = var.disposable ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "db_app" {
  secret_id = aws_secretsmanager_secret.this["db-app"].id
  secret_string_wo = jsonencode({
    username = "adpilot_app"
    password = ephemeral.random_password.db_app.result
    url      = "postgresql+psycopg://adpilot_app:${ephemeral.random_password.db_app.result}@${local.db_host}:5432/adpilot?sslmode=require"
  })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "db_migrator" {
  secret_id = aws_secretsmanager_secret.this["db-migrator"].id
  secret_string_wo = jsonencode({
    username = "adpilot_migrator"
    password = ephemeral.random_password.db_migrator.result
    url      = "postgresql+psycopg://adpilot_migrator:${ephemeral.random_password.db_migrator.result}@${local.db_host}:5432/adpilot?sslmode=require"
  })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "db_ops" {
  secret_id                = aws_secretsmanager_secret.this["db-ops"].id
  secret_string_wo         = jsonencode({ username = "adpilot_platform_ops", password = ephemeral.random_password.db_ops.result })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "keycloak_db" {
  secret_id                = aws_secretsmanager_secret.this["keycloak-db"].id
  secret_string_wo         = jsonencode({ username = "keycloak", password = ephemeral.random_password.keycloak_db.result })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "keycloak_admin" {
  secret_id                = aws_secretsmanager_secret.this["keycloak-admin"].id
  secret_string_wo         = jsonencode({ username = "admin", password = ephemeral.random_password.keycloak_admin.result })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "keycloak_web_client" {
  secret_id                = aws_secretsmanager_secret.this["keycloak-web-client"].id
  secret_string_wo         = jsonencode({ client_id = "adpilot-web", secret = ephemeral.random_password.keycloak_web_client.result })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "web_session" {
  secret_id                = aws_secretsmanager_secret.this["web-session"].id
  secret_string_wo         = jsonencode({ key = base64encode(ephemeral.random_password.web_session.result) })
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "redis" {
  secret_id = aws_secretsmanager_secret.this["redis"].id
  secret_string_wo = jsonencode({
    auth_token = ephemeral.random_password.redis.result
    url_api    = "rediss://:${ephemeral.random_password.redis.result}@${local.redis_host}:6379/0"
    url_web    = "rediss://:${ephemeral.random_password.redis.result}@${local.redis_host}:6379/1"
  })
  secret_string_wo_version = var.secrets_version
}

locals {
  secret_arn = { for k, v in aws_secretsmanager_secret.this : k => v.arn }
  # RDS-managed master credentials (rotated by RDS)
  rds_master_secret_arn = aws_db_instance.this.master_user_secret[0].secret_arn
}
