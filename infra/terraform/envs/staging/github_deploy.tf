# Role assumed by the deploy workflow (GitHub OIDC, environment "staging"): push images and
# run the one-off migrate / db-bootstrap tasks. Service updates are done by Terraform
# (apply role from ../../bootstrap), so the task definitions stay the single source of truth.
# Looked up by ARN, not by URL: the URL lookup calls iam:ListOpenIDConnectProviders (AWS provider
# v6 openid_connect_provider_data_source.go), which neither CI role has; by ARN it needs only
# iam:GetOpenIDConnectProvider and still fails the plan if bootstrap has not created the provider.
data "aws_iam_openid_connect_provider" "github" {
  arn = "arn:${local.partition}:iam::${local.account_id}:oidc-provider/token.actions.githubusercontent.com"
}

module "github_subjects" {
  source         = "../../modules/github_oidc_subjects"
  owner          = var.github_owner
  owner_id       = var.github_owner_id
  repository     = var.github_repository_name
  repository_id  = var.github_repository_id
  subject_format = var.github_subject_format
  trusted_branch = var.trusted_branch
  environment    = var.environment
}

# Exact environment subject only. The environment subject does not contain the ref, so the
# GitHub environment "staging" MUST restrict deployment branches to trusted_branch and require
# reviewers (manual GitHub setting; see ../../README.md). No pull_request subject is trusted.
resource "aws_iam_role" "deploy" {
  name                 = "${local.name}-gha-deploy"
  path                 = local.iam_path
  permissions_boundary = local.permissions_boundary_arn
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "GitHubStagingEnvironmentOnly"
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = data.aws_iam_openid_connect_provider.github.arn }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = module.github_subjects.environment_subject
        }
      }
    }]
  })
}

data "aws_iam_policy_document" "deploy" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPush"
    actions = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload",
      "ecr:DescribeImages", "ecr:GetDownloadUrlForLayer", "ecr:InitiateLayerUpload", "ecr:PutImage",
    "ecr:UploadLayerPart"]
    resources = [for r in aws_ecr_repository.this : r.arn]
  }
  statement {
    sid       = "EcrKms"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid     = "RunOneOffTasks"
    actions = ["ecs:RunTask"]
    resources = [
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${module.migrate.task_definition_family}:*",
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${module.db_bootstrap.task_definition_family}:*",
    ]
    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [aws_ecs_cluster.this.arn]
    }
  }
  statement {
    sid       = "ObserveTasks"
    actions   = ["ecs:DescribeTasks", "ecs:DescribeTaskDefinition", "ecs:DescribeServices"]
    resources = ["*"]
  }
  statement {
    sid     = "PassOneOffTaskRoles"
    actions = ["iam:PassRole"]
    resources = [module.migrate.execution_role_arn, module.migrate.task_role_arn,
    module.db_bootstrap.execution_role_arn, module.db_bootstrap.task_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }
  statement {
    sid     = "ReadOneOffTaskLogs"
    actions = ["logs:GetLogEvents", "logs:FilterLogEvents"]
    resources = ["arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:${module.migrate.log_group_name}:*",
    "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:${module.db_bootstrap.log_group_name}:*"]
  }
}

resource "aws_iam_role_policy" "deploy" {
  name   = "deploy"
  role   = aws_iam_role.deploy.id
  policy = data.aws_iam_policy_document.deploy.json
}
