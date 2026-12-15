resource "aws_ecs_cluster" "this" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = var.container_insights
  }
}

resource "aws_ecs_cluster_capacity_providers" "this" {
  cluster_name       = aws_ecs_cluster.this.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]
}

# Service Connect: web → http://api:8000 inside the VPC; the API is not exposed on the ALB
# (the browser only talks to the BFF, ADR-0004).
resource "aws_service_discovery_http_namespace" "this" {
  name = "${local.name}.internal"
}

locals {
  backend_env = {
    ADP_ENV            = var.environment
    ADP_LOG_JSON       = "true"
    ADP_LOG_LEVEL      = "INFO"
    ADP_OIDC_ISSUER    = local.issuer
    ADP_OIDC_AUDIENCE  = "adpilot-api"
    ADP_PUBLIC_WEB_URL = local.app_url
    # Staging telemetry in M0 = JSON logs + EMF queue metrics (worker stdout -> CloudWatch Logs
    # -> metrics, independent of OTel) + Container Insights + alarms. OTel TRACES stay off: no
    # collector (ADOT sidecar) is deployed, so enabling them would only fail to export to the
    # default localhost:4318. Turn on together with the ADOT follow-up (README).
    ADP_OTEL_ENABLED = "false"
    # Credential envelope encryption with the customer-managed `credentials` key (pinned by
    # ARN). IAM decides who may do what: the API may only GenerateDataKey (store, never read
    # back), the worker may only Decrypt — both only with the adpilot encryption context.
    # Never "local" in staging (the app refuses it).
    ADP_KMS_PROVIDER           = "aws"
    ADP_KMS_CREDENTIALS_KEY_ID = aws_kms_key.credentials.arn
    ADP_AWS_REGION             = var.region
  }
  backend_secrets = {
    ADP_DB_URL    = "${local.secret_arn["db-app"]}:url::"
    ADP_REDIS_URL = "${local.secret_arn["redis"]}:url_api::"
  }
  public_tasks = var.task_networking == "public"
  # web, api and Keycloak; the worker always runs on Spot.
  service_capacity_provider = var.fargate_spot ? "FARGATE_SPOT" : "FARGATE"
  common = {
    cluster_arn          = aws_ecs_cluster.this.arn
    subnet_ids           = local.public_tasks ? module.network.public_subnet_ids : module.network.private_subnet_ids
    assign_public_ip     = local.public_tasks
    logs_kms_key_arn     = aws_kms_key.data.arn
    log_retention_days   = var.log_retention_days
    cpu_architecture     = var.cpu_architecture
    secrets_kms_key_arns = [aws_kms_key.data.arn]
  }
}

# ---------------------------------------------------------------- task role policies
data "aws_iam_policy_document" "api_task" {
  statement {
    sid       = "AssetsReadWrite"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.this["assets"].arn}/org/*"]
  }
  statement {
    sid       = "AssetsBucketKey"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid       = "CredentialsEncryptOnly" # API stores OAuth tokens but can never read them back
    actions   = ["kms:GenerateDataKey"]
    resources = [aws_kms_key.credentials.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:adpilot:purpose"
      values   = ["credential-dek"] # backend/src/adpilot/core/security/crypto.py KMS_ENCRYPTION_CONTEXT
    }
  }
}

data "aws_iam_policy_document" "worker_task" {
  statement {
    sid       = "AssetsReadWrite"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.this["assets"].arn}/org/*", "${aws_s3_bucket.this["raw"].arn}/org/*"]
  }
  statement {
    sid       = "BucketKey"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid       = "CredentialsDecrypt" # provider calls run in workers
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.credentials.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:adpilot:purpose"
      values   = ["credential-dek"]
    }
  }
}

# -------------------------------------------------------------------- services
module "web" {
  source                        = "../../modules/ecs_service"
  iam_path                      = local.iam_path
  permissions_boundary_arn      = local.permissions_boundary_arn
  name                          = "${local.name}-web"
  image                         = local.image.web
  cpu                           = 256
  memory                        = 512
  desired_count                 = var.desired_count
  capacity_provider             = local.service_capacity_provider
  container_port                = 3000
  target_group_arn              = aws_lb_target_group.web.arn
  security_group_ids            = [local.sg["web"]]
  service_connect_namespace_arn = aws_service_discovery_http_namespace.this.arn
  writable_paths                = ["/tmp", "/app/.next/cache"]
  container_health_check        = "wget -qO- http://127.0.0.1:3000/healthz || exit 1"
  environment = {
    NODE_ENV = "production"
    # Next.js standalone binds to $HOSTNAME. The ECS awsvpc runtime sets
    # HOSTNAME to the task's ip-… name, overriding the image's ENV, so the
    # server would listen only on the ENI address and the 127.0.0.1 container
    # health check would fail. An explicit task-definition value wins.
    HOSTNAME       = "0.0.0.0"
    APP_URL        = local.app_url
    API_URL        = "http://api:8000"
    OIDC_ISSUER    = local.issuer
    OIDC_CLIENT_ID = "adpilot-web"
  }
  secrets = {
    OIDC_CLIENT_SECRET     = "${local.secret_arn["keycloak-web-client"]}:secret::"
    SESSION_ENCRYPTION_KEY = "${local.secret_arn["web-session"]}:key::"
    REDIS_URL              = "${local.secret_arn["redis"]}:url_web::"
  }
  secret_arns          = [local.secret_arn["keycloak-web-client"], local.secret_arn["web-session"], local.secret_arn["redis"]]
  cluster_arn          = local.common.cluster_arn
  subnet_ids           = local.common.subnet_ids
  assign_public_ip     = local.common.assign_public_ip
  logs_kms_key_arn     = local.common.logs_kms_key_arn
  log_retention_days   = local.common.log_retention_days
  cpu_architecture     = local.common.cpu_architecture
  secrets_kms_key_arns = local.common.secrets_kms_key_arns
}

module "api" {
  source                        = "../../modules/ecs_service"
  iam_path                      = local.iam_path
  permissions_boundary_arn      = local.permissions_boundary_arn
  name                          = "${local.name}-api"
  image                         = local.image.backend
  command                       = ["uvicorn", "--factory", "adpilot.main_api:app", "--host", "0.0.0.0", "--port", "8000"]
  cpu                           = 256 # low-cost staging profile (was 512/1024)
  memory                        = 512
  desired_count                 = var.desired_count
  capacity_provider             = local.service_capacity_provider
  container_port                = 8000
  security_group_ids            = [local.sg["api"]]
  service_connect_namespace_arn = aws_service_discovery_http_namespace.this.arn
  service_connect_server        = "api"
  container_health_check        = "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)\""
  environment                   = local.backend_env
  secrets                       = local.backend_secrets
  secret_arns                   = [local.secret_arn["db-app"], local.secret_arn["redis"]]
  task_role_policies            = { app = data.aws_iam_policy_document.api_task.json }
  cluster_arn                   = local.common.cluster_arn
  subnet_ids                    = local.common.subnet_ids
  assign_public_ip              = local.common.assign_public_ip
  logs_kms_key_arn              = local.common.logs_kms_key_arn
  log_retention_days            = local.common.log_retention_days
  cpu_architecture              = local.common.cpu_architecture
  secrets_kms_key_arns          = local.common.secrets_kms_key_arns
}

module "worker" {
  source                   = "../../modules/ecs_service"
  iam_path                 = local.iam_path
  permissions_boundary_arn = local.permissions_boundary_arn
  name                     = "${local.name}-worker"
  image                    = local.image.backend
  command                  = ["python", "-m", "adpilot.main_worker", "--concurrency", "4"]
  cpu                      = 256 # low-cost staging profile (was 512/1024); I/O-bound jobs
  memory                   = 512
  desired_count            = var.desired_count
  capacity_provider        = "FARGATE_SPOT" # interruptions are safe: stalled-job recovery is tested (spike Q-04)
  stop_timeout             = 120            # Fargate maximum; lets an in-flight step finish on SIGTERM
  security_group_ids       = [local.sg["worker"]]
  environment              = local.backend_env
  secrets                  = local.backend_secrets
  secret_arns              = [local.secret_arn["db-app"], local.secret_arn["redis"]]
  task_role_policies       = { app = data.aws_iam_policy_document.worker_task.json }
  cluster_arn              = local.common.cluster_arn
  subnet_ids               = local.common.subnet_ids
  assign_public_ip         = local.common.assign_public_ip
  logs_kms_key_arn         = local.common.logs_kms_key_arn
  log_retention_days       = local.common.log_retention_days
  cpu_architecture         = local.common.cpu_architecture
  secrets_kms_key_arns     = local.common.secrets_kms_key_arns
}

module "keycloak" {
  source                            = "../../modules/ecs_service"
  iam_path                          = local.iam_path
  permissions_boundary_arn          = local.permissions_boundary_arn
  name                              = "${local.name}-keycloak"
  image                             = local.image.keycloak
  cpu                               = 512  # low-cost staging profile (was 1024/2048): optimized
  memory                            = 1024 # build, JVM heap = 70 % of 1 GB; raise if it OOMs
  desired_count                     = var.desired_count
  capacity_provider                 = local.service_capacity_provider
  container_port                    = 8080
  extra_ports                       = [9000]
  target_group_arn                  = aws_lb_target_group.keycloak.arn
  health_check_grace_period_seconds = 300 # slower start on 0.5 vCPU
  security_group_ids                = [local.sg["keycloak"]]
  readonly_root_filesystem          = false # Keycloak writes to /opt/keycloak/data at runtime
  environment = {
    KC_DB_URL                   = "jdbc:postgresql://${local.db_host}:5432/keycloak?sslmode=require"
    KC_DB_USERNAME              = "keycloak"
    KC_HOSTNAME                 = "https://${local.auth_host}"
    KC_HTTP_ENABLED             = "true" # TLS terminates at the ALB
    KC_PROXY_HEADERS            = "xforwarded"
    KC_BOOTSTRAP_ADMIN_USERNAME = "admin"
    ADP_APP_URL                 = local.app_url
  }
  secrets = {
    KC_DB_PASSWORD              = "${local.secret_arn["keycloak-db"]}:password::"
    KC_BOOTSTRAP_ADMIN_PASSWORD = "${local.secret_arn["keycloak-admin"]}:password::"
    ADP_KC_WEB_CLIENT_SECRET    = "${local.secret_arn["keycloak-web-client"]}:secret::"
  }
  secret_arns          = [local.secret_arn["keycloak-db"], local.secret_arn["keycloak-admin"], local.secret_arn["keycloak-web-client"]]
  cluster_arn          = local.common.cluster_arn
  subnet_ids           = local.common.subnet_ids
  assign_public_ip     = local.common.assign_public_ip
  logs_kms_key_arn     = local.common.logs_kms_key_arn
  log_retention_days   = local.common.log_retention_days
  cpu_architecture     = local.common.cpu_architecture
  secrets_kms_key_arns = local.common.secrets_kms_key_arns
}

# ------------------------------------------------- one-off tasks (aws ecs run-task)
module "migrate" {
  source                   = "../../modules/ecs_service"
  iam_path                 = local.iam_path
  permissions_boundary_arn = local.permissions_boundary_arn
  name                     = "${local.name}-migrate"
  is_service               = false
  image                    = local.image.migrate
  command                  = ["alembic", "upgrade", "head"]
  cpu                      = 256
  memory                   = 512
  security_group_ids       = [local.sg["jobs"]]
  environment              = { ADP_ENV = var.environment }
  secrets                  = { ADP_DB_MIGRATOR_URL = "${local.secret_arn["db-migrator"]}:url::" }
  secret_arns              = [local.secret_arn["db-migrator"]]
  cluster_arn              = local.common.cluster_arn
  subnet_ids               = local.common.subnet_ids
  assign_public_ip         = local.common.assign_public_ip
  logs_kms_key_arn         = local.common.logs_kms_key_arn
  log_retention_days       = local.common.log_retention_days
  cpu_architecture         = local.common.cpu_architecture
  secrets_kms_key_arns     = local.common.secrets_kms_key_arns
}

# Creates roles/databases and syncs role passwords with Secrets Manager, as the RDS master
# user. Runs the SQL files from infra/db verbatim (tested in CI as a non-superuser admin).
module "db_bootstrap" {
  source                   = "../../modules/ecs_service"
  iam_path                 = local.iam_path
  permissions_boundary_arn = local.permissions_boundary_arn
  name                     = "${local.name}-db-bootstrap"
  is_service               = false
  image                    = "public.ecr.aws/docker/library/postgres:17-alpine"
  command = ["sh", "-c", join(" && ", [
    "echo \"$BOOTSTRAP_SQL_B64\" | base64 -d > /tmp/bootstrap.sql",
    "echo \"$SYNC_SQL_B64\" | base64 -d > /tmp/sync.sql",
    "psql -d postgres -v migrator_password=\"$MIGRATOR_PASSWORD\" -v app_password=\"$APP_PASSWORD\" -v ops_password=\"$OPS_PASSWORD\" -v dbname=adpilot -f /tmp/bootstrap.sql",
    "psql -d postgres -v migrator_password=\"$MIGRATOR_PASSWORD\" -v app_password=\"$APP_PASSWORD\" -v ops_password=\"$OPS_PASSWORD\" -v kc_password=\"$KEYCLOAK_DB_PASSWORD\" -f /tmp/sync.sql",
    "echo bootstrap-complete",
  ])]
  cpu                = 256
  memory             = 512
  security_group_ids = [local.sg["jobs"]]
  environment = {
    PGHOST            = local.db_host
    PGUSER            = aws_db_instance.this.username
    PGSSLMODE         = "require"
    BOOTSTRAP_SQL_B64 = filebase64("${path.module}/../../../db/bootstrap.sql")
    SYNC_SQL_B64      = filebase64("${path.module}/../../../db/sync-passwords-and-keycloak.sql")
  }
  secrets = {
    PGPASSWORD           = "${local.rds_master_secret_arn}:password::"
    MIGRATOR_PASSWORD    = "${local.secret_arn["db-migrator"]}:password::"
    APP_PASSWORD         = "${local.secret_arn["db-app"]}:password::"
    OPS_PASSWORD         = "${local.secret_arn["db-ops"]}:password::"
    KEYCLOAK_DB_PASSWORD = "${local.secret_arn["keycloak-db"]}:password::"
  }
  secret_arns = [local.rds_master_secret_arn, local.secret_arn["db-migrator"], local.secret_arn["db-app"],
  local.secret_arn["db-ops"], local.secret_arn["keycloak-db"]]
  cluster_arn          = local.common.cluster_arn
  subnet_ids           = local.common.subnet_ids
  assign_public_ip     = local.common.assign_public_ip
  logs_kms_key_arn     = local.common.logs_kms_key_arn
  log_retention_days   = local.common.log_retention_days
  cpu_architecture     = local.common.cpu_architecture
  secrets_kms_key_arns = local.common.secrets_kms_key_arns
}
