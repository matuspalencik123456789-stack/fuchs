# ------------------------------------------------------------------ PostgreSQL
resource "aws_db_subnet_group" "this" {
  name       = local.name
  subnet_ids = module.network.data_subnet_ids
}

resource "aws_db_parameter_group" "this" {
  name   = "${local.name}-pg17"
  family = "postgres17"
  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot" # static parameter: AWS stores it this way (else a perpetual diff)
  }
  parameter {
    name  = "log_min_duration_statement"
    value = "1000" # log statements slower than 1 s
  }
  parameter {
    name  = "idle_in_transaction_session_timeout"
    value = "60000"
  }
}

# Trivy AVD-AWS-0077 ("very low backup retention") is accepted for THIS resource only: the AWS
# Free account plan caps retention (see var.db_backup_retention_days); staging is disposable and
# holds no real data (Q-08). Owner decision 2026-12-15, ADR-0013. Remove with the paid plan.
# RDS creates /aws/rds/instance/<id>/postgresql on its own when log export is on — without
# retention or KMS, and outside Terraform, so destroy left it behind (staging window 1).
# Created first here so RDS writes into a managed, encrypted, expiring group.
resource "aws_cloudwatch_log_group" "rds" {
  name              = "/aws/rds/instance/${local.name}/postgresql"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.data.arn
}

#trivy:ignore:AVD-AWS-0077
resource "aws_db_instance" "this" {
  identifier            = local.name
  engine                = "postgres"
  engine_version        = "17"
  instance_class        = var.db_instance_class
  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_max_allocated_storage_gb
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.data.arn

  db_name  = "postgres"
  username = "adpilot_admin"
  # Master password generated and rotated by RDS in Secrets Manager — never in Terraform state.
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.data.arn

  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [local.sg["db"]]
  parameter_group_name   = aws_db_parameter_group.this.name
  publicly_accessible    = false
  # Enabled so IAM auth can be adopted without a reboot; apps currently use Secrets Manager passwords.
  iam_database_authentication_enabled = true
  multi_az                            = var.db_multi_az

  backup_retention_period    = var.db_backup_retention_days
  backup_window              = "02:00-03:00"
  maintenance_window         = "sun:03:30-sun:04:30"
  auto_minor_version_upgrade = true
  copy_tags_to_snapshot      = true
  deletion_protection        = var.deletion_protection
  # Disposable staging: no final snapshot (it would outlive the environment and keep costing).
  skip_final_snapshot       = var.disposable
  final_snapshot_identifier = var.disposable ? null : "${local.name}-final"

  performance_insights_enabled          = true
  performance_insights_kms_key_id       = aws_kms_key.data.arn
  performance_insights_retention_period = 7 # free tier
  enabled_cloudwatch_logs_exports       = ["postgresql"]

  depends_on = [aws_cloudwatch_log_group.rds]
}

# ------------------------------------------------------------- Valkey (Redis API)
resource "aws_elasticache_subnet_group" "this" {
  name       = local.name
  subnet_ids = module.network.data_subnet_ids
}

resource "aws_elasticache_replication_group" "this" {
  replication_group_id       = local.name
  description                = "${local.name} cache, rate limits, BFF sessions"
  engine                     = "valkey"
  engine_version             = "8.0"
  node_type                  = var.cache_node_type
  num_cache_clusters         = 1 # staging: single node (sessions are re-creatable; Redis holds no system of record)
  port                       = 6379
  subnet_group_name          = aws_elasticache_subnet_group.this.name
  security_group_ids         = [local.sg["cache"]]
  at_rest_encryption_enabled = true
  kms_key_id                 = aws_kms_key.data.arn
  transit_encryption_enabled = true
  # Write-only: the token never enters Terraform state (same ephemeral value goes to Secrets Manager).
  auth_token_wo              = ephemeral.random_password.redis.result
  auth_token_wo_version      = var.secrets_version
  automatic_failover_enabled = false
  snapshot_retention_limit   = 1
  apply_immediately          = true
  auto_minor_version_upgrade = true
}
