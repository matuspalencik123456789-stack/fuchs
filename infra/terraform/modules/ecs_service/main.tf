data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  volumes = var.readonly_root_filesystem ? { for i, p in var.writable_paths : "scratch-${i}" => p } : {}
  container = merge(
    {
      name                   = "app"
      image                  = var.image
      essential              = true
      readonlyRootFilesystem = var.readonly_root_filesystem
      stopTimeout            = var.stop_timeout
      environment            = [for k, v in var.environment : { name = k, value = v }]
      secrets                = [for k, v in var.secrets : { name = k, valueFrom = v }]
      mountPoints            = [for n, p in local.volumes : { sourceVolume = n, containerPath = p, readOnly = false }]
      linuxParameters        = { initProcessEnabled = true }
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.this.name
          awslogs-region        = data.aws_region.current.region
          awslogs-stream-prefix = "app"
        }
      }
    },
    var.command == null ? {} : { command = var.command },
    var.container_port == null ? {} : {
      portMappings = concat(
        [{ name = "http", containerPort = var.container_port, protocol = "tcp", appProtocol = "http" }],
        [for p in var.extra_ports : { name = "port-${p}", containerPort = p, protocol = "tcp" }],
      )
    },
    var.container_health_check == null ? {} : {
      healthCheck = { command = ["CMD-SHELL", var.container_health_check], interval = 30, timeout = 5, retries = 3, startPeriod = 60 }
    },
  )
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/adpilot/ecs/${var.name}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn
}

# ------------------------------------------------------------------- IAM roles
data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# Execution role: pull image, write logs, read ONLY this service's secrets.
resource "aws_iam_role" "execution" {
  name                 = "${var.name}-exec"
  path                 = var.iam_path
  permissions_boundary = var.permissions_boundary_arn
  assume_role_policy   = data.aws_iam_policy_document.ecs_tasks_assume.json
}

resource "aws_iam_role_policy_attachment" "execution_base" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  count = length(var.secret_arns) > 0 ? 1 : 0
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = var.secret_arns
  }
  dynamic "statement" {
    for_each = length(var.secrets_kms_key_arns) > 0 ? [1] : []
    content {
      actions   = ["kms:Decrypt"]
      resources = var.secrets_kms_key_arns
    }
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  count  = length(var.secret_arns) > 0 ? 1 : 0
  name   = "read-own-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets[0].json
}

# Task role: what the application itself may call. Empty unless a policy is given.
resource "aws_iam_role" "task" {
  name                 = "${var.name}-task"
  path                 = var.iam_path
  permissions_boundary = var.permissions_boundary_arn
  assume_role_policy   = data.aws_iam_policy_document.ecs_tasks_assume.json
}

# for_each over a map with STATIC keys: the policy JSON is only known after apply (it embeds
# bucket/KMS ARNs), so `count = json == null ? 0 : 1` cannot be planned on a fresh account.
resource "aws_iam_role_policy" "task" {
  for_each = var.task_role_policies
  name     = each.key
  role     = aws_iam_role.task.id
  policy   = each.value
}

data "aws_iam_policy_document" "exec_command" {
  count = var.enable_execute_command ? 1 : 0
  statement {
    actions = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "exec_command" {
  count  = var.enable_execute_command ? 1 : 0
  name   = "ecs-exec"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.exec_command[0].json
}

# ------------------------------------------------------------ task definition
resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  container_definitions    = jsonencode([local.container])

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }

  dynamic "volume" {
    for_each = local.volumes
    content {
      name = volume.key
    }
  }
}

# --------------------------------------------------------------------- service
resource "aws_ecs_service" "this" {
  count                             = var.is_service ? 1 : 0
  name                              = var.name
  cluster                           = var.cluster_arn
  task_definition                   = aws_ecs_task_definition.this.arn
  desired_count                     = var.desired_count
  enable_execute_command            = var.enable_execute_command
  propagate_tags                    = "SERVICE"
  health_check_grace_period_seconds = var.target_group_arn == null ? null : var.health_check_grace_period_seconds

  capacity_provider_strategy {
    capacity_provider = var.capacity_provider
    weight            = 1
  }

  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = var.security_group_ids
    assign_public_ip = var.assign_public_ip
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  dynamic "load_balancer" {
    for_each = var.target_group_arn == null ? [] : [1]
    content {
      target_group_arn = var.target_group_arn
      container_name   = "app"
      container_port   = var.container_port
    }
  }

  dynamic "service_connect_configuration" {
    for_each = var.service_connect_namespace_arn == null ? [] : [1]
    content {
      enabled   = true
      namespace = var.service_connect_namespace_arn
      dynamic "service" {
        for_each = var.service_connect_server == null ? [] : [1]
        content {
          port_name      = "http"
          discovery_name = var.service_connect_server
          client_alias {
            port     = var.container_port
            dns_name = var.service_connect_server
          }
        }
      }
    }
  }
}
