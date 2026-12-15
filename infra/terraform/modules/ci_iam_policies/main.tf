# All IAM documents for the CI roles, as plain values (no providers) so they can be
# tested offline with exact inputs (tests/policies.tftest.hcl) and validated with IAM
# Access Analyzer (scripts/validate-iam-policies.sh) once AWS access exists.

locals {
  oidc_host         = "token.actions.githubusercontent.com"
  partition         = var.partition
  account_id        = var.account_id
  oidc_arn          = var.oidc_provider_arn
  state_bucket_arn  = "arn:${local.partition}:s3:::${var.state_bucket_name}"
  state_object_arn  = "${local.state_bucket_arn}/${var.staging_state_key}"
  state_lock_arn    = "${local.state_bucket_arn}/${var.staging_state_key}.tflock"
  state_key_prefix  = dirname(var.staging_state_key)
  iam_prefix        = "arn:${local.partition}:iam::${local.account_id}"
  staging_role_arns = "${local.iam_prefix}:role/adpilot/staging/*"
  # PassRole targets by exact name pattern (modules/ecs_service: <name>-exec / <name>-task;
  # modules/network: <name>-vpc-flow-logs). The GitHub deploy role is never passable.
  ecs_task_role_arns = [
    "${local.iam_prefix}:role/adpilot/staging/adpilot-staging-*-exec",
    "${local.iam_prefix}:role/adpilot/staging/adpilot-staging-*-task",
  ]
  flow_logs_role_arn = "${local.iam_prefix}:role/adpilot/staging/adpilot-staging-vpc-flow-logs"
  boundary_arn       = "${local.iam_prefix}:policy/adpilot/${var.boundary_name}"
  bootstrap_roles    = ["${local.iam_prefix}:role/adpilot/adpilot-gha-*"]
  bootstrap_policys  = ["${local.iam_prefix}:policy/adpilot/*"]
  region_condition   = { StringEquals = { "aws:RequestedRegion" = var.region } }
}

# ===================================================================== policies
# All documents are plain jsonencode() values so `terraform test` can assert them
# offline (tests/policies.tftest.hcl) and scripts/validate-iam-policies.sh can feed
# them to IAM Access Analyzer once AWS access exists.
locals {
  # Exact subject match (StringEquals) — never StringLike, never a wildcard.
  trust = {
    # Plan: pushes to the ONE protected branch only. No pull_request subject is trusted,
    # so no pull request (fork or not) can obtain AWS credentials.
    plan = {
      Version = "2012-10-17"
      Statement = [{
        Sid       = "GitHubTrustedBranchOnly"
        Effect    = "Allow"
        Action    = "sts:AssumeRoleWithWebIdentity"
        Principal = { Federated = local.oidc_arn }
        Condition = {
          StringEquals = {
            "${local.oidc_host}:aud" = "sts.amazonaws.com"
            "${local.oidc_host}:sub" = var.branch_subject
          }
        }
      }]
    }
    # Apply: jobs bound to the protected GitHub environment. The environment subject does
    # NOT prove the branch — the environment's deployment-branch rule must restrict it to
    # trusted_branch (manual GitHub setting, see README).
    apply = {
      Version = "2012-10-17"
      Statement = [{
        Sid       = "GitHubStagingEnvironmentOnly"
        Effect    = "Allow"
        Action    = "sts:AssumeRoleWithWebIdentity"
        Principal = { Federated = local.oidc_arn }
        Condition = {
          StringEquals = {
            "${local.oidc_host}:aud" = "sts.amazonaws.com"
            "${local.oidc_host}:sub" = var.environment_subject
          }
        }
      }]
    }
  }

  # KMS use of the state key only through S3, only for objects under the staging prefix.
  # Requires the state bucket WITHOUT an S3 Bucket Key (bootstrap/main.tf): with a Bucket Key
  # the encryption context is the bucket ARN and this condition would deny every request.
  state_kms_conditions = {
    StringEquals = { "kms:ViaService" = "s3.${var.region}.amazonaws.com" }
    StringLike   = { "kms:EncryptionContext:aws:s3:arn" = ["${local.state_bucket_arn}/${local.state_key_prefix}/*"] }
  }
  state_list = {
    Sid      = "ListStagingStatePrefix"
    Effect   = "Allow"
    Action   = "s3:ListBucket"
    Resource = local.state_bucket_arn
    # `env:/` covers the backend's workspace listing (verify on first real init; see README).
    Condition = { StringLike = { "s3:prefix" = ["${local.state_key_prefix}/*", "env:/*"] } }
  }
  state_lock = {
    Sid      = "S3NativeLockFile"
    Effect   = "Allow"
    Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    Resource = local.state_lock_arn
  }

  policies = {
    state_bucket = jsonencode({
      Version = "2012-10-17"
      Statement = [{
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Action    = "s3:*"
        Principal = "*"
        Resource  = [local.state_bucket_arn, "${local.state_bucket_arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }]
    })

    # Terraform plan: read state; write ONLY the lock file (HashiCorp S3 backend model).
    state_plan = jsonencode({
      Version = "2012-10-17"
      Statement = [
        local.state_list,
        { Sid = "ReadStagingState", Effect = "Allow", Action = "s3:GetObject", Resource = local.state_object_arn },
        local.state_lock,
        {
          Sid       = "StateKeyViaS3"
          Effect    = "Allow"
          Action    = ["kms:Decrypt", "kms:GenerateDataKey", "kms:Encrypt"] # Encrypt/GenerateDataKey: lock file
          Resource  = var.state_kms_key_arn
          Condition = local.state_kms_conditions
        },
      ]
    })

    # Terraform apply: read + write state (no DeleteObject on the state file); lock file.
    state_apply = jsonencode({
      Version = "2012-10-17"
      Statement = [
        local.state_list,
        { Sid = "ReadWriteStagingState", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = local.state_object_arn },
        local.state_lock,
        {
          Sid       = "StateKeyViaS3"
          Effect    = "Allow"
          Action    = ["kms:Decrypt", "kms:GenerateDataKey", "kms:Encrypt"]
          Resource  = var.state_kms_key_arn
          Condition = local.state_kms_conditions
        },
      ]
    })

    # Plan role: read-only, scoped to what `terraform plan` of envs/staging refreshes.
    # Replaces AWS ReadOnlyAccess (which included s3:GetObject on every bucket).
    plan_read = jsonencode({
      Version = "2012-10-17"
      Statement = concat([
        {
          Sid    = "DescribeRegionalServices"
          Effect = "Allow"
          Action = [
            "ec2:Describe*", "ecs:Describe*", "ecs:List*", "rds:Describe*", "rds:ListTagsForResource",
            "elasticache:Describe*", "elasticache:List*", "elasticloadbalancing:Describe*", "acm:Describe*",
            "acm:List*", "wafv2:Get*", "wafv2:List*", "servicediscovery:Get*", "servicediscovery:List*",
            "application-autoscaling:Describe*", "cloudwatch:Describe*", "cloudwatch:Get*", "cloudwatch:List*",
            "sns:Get*", "sns:List*", "logs:Describe*", "logs:List*", "kms:Describe*", "kms:Get*", "kms:List*",
            "secretsmanager:DescribeSecret", "secretsmanager:GetResourcePolicy", "secretsmanager:ListSecrets",
            "secretsmanager:ListSecretVersionIds", "ecr:Describe*", "ecr:List*", "ecr:GetLifecyclePolicy",
            "ecr:GetRepositoryPolicy",
          ]
          # Describe/List APIs of these services do not support resource-level permissions.
          Resource  = "*"
          Condition = local.region_condition
        },
        {
          # Bucket ARNs only → no object reads. s3:ListBucket is required because the provider's
          # bucket refresh starts with HeadBucket (AWS provider v6 s3/bucket.go findBucket); it
          # reveals object keys of staging buckets, never object contents.
          Sid      = "StagingBucketMetadataOnly"
          Effect   = "Allow"
          Action   = ["s3:ListBucket", "s3:GetBucket*", "s3:GetEncryptionConfiguration", "s3:GetLifecycleConfiguration", "s3:GetAccelerateConfiguration", "s3:GetReplicationConfiguration"]
          Resource = "arn:${local.partition}:s3:::adpilot-staging-*"
        },
        {
          Sid      = "Budgets"
          Effect   = "Allow"
          Action   = ["budgets:ViewBudget", "budgets:ListTagsForResource"]
          Resource = "arn:${local.partition}:budgets::${local.account_id}:budget/adpilot-staging-*"
        },
        {
          Sid      = "IamReadProjectRoles"
          Effect   = "Allow"
          Action   = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:ListInstanceProfilesForRole", "iam:GetPolicy", "iam:GetPolicyVersion", "iam:GetOpenIDConnectProvider"]
          Resource = ["${local.iam_prefix}:role/adpilot/*", "${local.iam_prefix}:policy/adpilot/*", "${local.iam_prefix}:oidc-provider/${local.oidc_host}", "arn:${local.partition}:iam::aws:policy/*"]
        },
      ], local.route53_plan_statements)
    })

    # Permissions boundary: the MAXIMUM any role created by the staging stack can do —
    # ECS task/execution roles, the VPC flow-logs role and the GitHub deploy role.
    # No IAM writes (except PassRole of staging roles to ECS), so created roles cannot escalate.
    staging_boundary = jsonencode({
      Version = "2012-10-17"
      Statement = [
        { Sid = "Logs", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "logs:GetLogEvents", "logs:FilterLogEvents"], Resource = "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/adpilot/*" },
        { Sid = "EcrToken", Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
        {
          Sid    = "EcrRepos"
          Effect = "Allow"
          Action = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:CompleteLayerUpload",
          "ecr:InitiateLayerUpload", "ecr:PutImage", "ecr:UploadLayerPart", "ecr:DescribeImages"]
          Resource = "arn:${local.partition}:ecr:${var.region}:${local.account_id}:repository/adpilot/*"
        },
        {
          Sid    = "StagingSecrets"
          Effect = "Allow"
          Action = "secretsmanager:GetSecretValue"
          Resource = ["arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:adpilot-staging/*",
          "arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:rds!db-*"]
        },
        {
          Sid       = "StagingKeys"
          Effect    = "Allow"
          Action    = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"]
          Resource  = "arn:${local.partition}:kms:${var.region}:${local.account_id}:key/*"
          Condition = { StringEquals = { "aws:ResourceTag/Project" = "adpilot", "aws:ResourceTag/Environment" = "staging" } }
        },
        { Sid = "StagingObjects", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], Resource = "arn:${local.partition}:s3:::adpilot-staging-*/*" },
        { Sid = "EcsExec", Effect = "Allow", Action = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"], Resource = "*" },
        { Sid = "OneOffTasks", Effect = "Allow", Action = ["ecs:RunTask", "ecs:DescribeTasks", "ecs:DescribeTaskDefinition", "ecs:DescribeServices"], Resource = "*", Condition = local.region_condition },
        {
          Sid       = "PassEcsTaskRolesToEcs"
          Effect    = "Allow"
          Action    = "iam:PassRole"
          Resource  = local.ecs_task_role_arns
          Condition = { StringEquals = { "iam:PassedToService" = "ecs-tasks.amazonaws.com" } }
        },
      ]
    })

  }
}

# Apply role. Resource "*" remains only where AWS has no resource-level authorization for
# the create/describe calls of a service (EC2/VPC, ELB, RDS, ElastiCache, ECS, ACM, WAF,
# Cloud Map, CloudWatch, SNS) — those are limited to the staging region instead.
# Split into two managed policies: one document would exceed IAM's 6,144-character limit.
# Explicit denies apply across every policy attached to the role.
locals {
  apply_statements = concat(local.apply_statements_base, local.route53_apply_statements)
  apply_statements_base = [
    {
      Sid       = "RegionalServicesWithoutResourceLevelCreate"
      Effect    = "Allow"
      Action    = ["ec2:*", "ecs:*", "rds:*", "elasticache:*", "elasticloadbalancing:*", "acm:*", "wafv2:*", "servicediscovery:*", "application-autoscaling:*", "cloudwatch:*", "sns:*"]
      Resource  = "*"
      Condition = local.region_condition
    },
    { Sid = "EcrProjectRepos", Effect = "Allow", Action = "ecr:*", Resource = "arn:${local.partition}:ecr:${var.region}:${local.account_id}:repository/adpilot/*" },
    { Sid = "EcrAccountLevel", Effect = "Allow", Action = ["ecr:GetAuthorizationToken", "ecr:DescribeRegistry"], Resource = "*" },
    { Sid = "ProjectLogGroups", Effect = "Allow", Action = "logs:*", Resource = ["arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/adpilot/*", "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/adpilot/*:*"] },
    # RDS log export writes to a fixed AWS name; managing it in Terraform gives it retention + KMS
    # and lets destroy remove it. Scoped to the staging instance's group only.
    { Sid = "RdsExportLogGroup", Effect = "Allow", Action = "logs:*", Resource = ["arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/rds/instance/adpilot-staging/postgresql", "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/rds/instance/adpilot-staging/postgresql:*"] },
    { Sid = "LogGroupDiscovery", Effect = "Allow", Action = ["logs:DescribeLogGroups"], Resource = "*" },
    {
      Sid    = "StagingSecrets" # incl. the RDS-managed master secret created during CreateDBInstance
      Effect = "Allow"
      Action = "secretsmanager:*"
      Resource = ["arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:adpilot-staging/*",
      "arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:rds!db-*"]
    },
    { Sid = "SecretsDiscovery", Effect = "Allow", Action = ["secretsmanager:ListSecrets"], Resource = "*" },
    { Sid = "StagingBucketsOnly", Effect = "Allow", Action = "s3:*", Resource = ["arn:${local.partition}:s3:::adpilot-staging-*", "arn:${local.partition}:s3:::adpilot-staging-*/*"] },
    {
      Sid       = "CreateTaggedKeys"
      Effect    = "Allow"
      Action    = ["kms:CreateKey", "kms:TagResource"]
      Resource  = "*"
      Condition = { StringEquals = { "aws:RequestTag/Project" = "adpilot", "aws:RequestTag/Environment" = "staging" } }
    },
    {
      Sid       = "ManageStagingKeys"
      Effect    = "Allow"
      Action    = "kms:*"
      Resource  = "arn:${local.partition}:kms:${var.region}:${local.account_id}:key/*"
      Condition = { StringEquals = { "aws:ResourceTag/Project" = "adpilot", "aws:ResourceTag/Environment" = "staging" } }
    },
    { Sid = "StagingKeyAliases", Effect = "Allow", Action = ["kms:CreateAlias", "kms:DeleteAlias", "kms:UpdateAlias"], Resource = "arn:${local.partition}:kms:${var.region}:${local.account_id}:alias/adpilot-staging-*" },
    { Sid = "KmsDiscovery", Effect = "Allow", Action = ["kms:ListAliases", "kms:ListKeys"], Resource = "*" },
    { Sid = "StagingBudget", Effect = "Allow", Action = "budgets:*", Resource = "arn:${local.partition}:budgets::${local.account_id}:budget/adpilot-staging-*" },
    {
      Sid       = "RoleWritesRequireBoundary"
      Effect    = "Allow"
      Action    = ["iam:CreateRole", "iam:PutRolePermissionsBoundary", "iam:PutRolePolicy", "iam:DeleteRolePolicy"]
      Resource  = local.staging_role_arns
      Condition = { StringEquals = { "iam:PermissionsBoundary" = local.boundary_arn } }
    },
    {
      Sid      = "AttachOnlyEcsExecutionManagedPolicy"
      Effect   = "Allow"
      Action   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
      Resource = local.staging_role_arns
      Condition = {
        StringEquals = { "iam:PermissionsBoundary" = local.boundary_arn }
        ArnEquals    = { "iam:PolicyARN" = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy" }
      }
    },
    {
      Sid      = "ManageStagingRoles"
      Effect   = "Allow"
      Action   = ["iam:DeleteRole", "iam:UpdateRole", "iam:UpdateRoleDescription", "iam:UpdateAssumeRolePolicy", "iam:TagRole", "iam:UntagRole"]
      Resource = local.staging_role_arns
    },
    {
      Sid       = "PassEcsTaskRoles"
      Effect    = "Allow"
      Action    = "iam:PassRole"
      Resource  = local.ecs_task_role_arns
      Condition = { StringEquals = { "iam:PassedToService" = "ecs-tasks.amazonaws.com" } }
    },
    {
      Sid       = "PassFlowLogsRole"
      Effect    = "Allow"
      Action    = "iam:PassRole"
      Resource  = local.flow_logs_role_arn
      Condition = { StringEquals = { "iam:PassedToService" = "vpc-flow-logs.amazonaws.com" } }
    },
    {
      Sid       = "ServiceLinkedRoles"
      Effect    = "Allow"
      Action    = "iam:CreateServiceLinkedRole"
      Resource  = "${local.iam_prefix}:role/aws-service-role/*"
      Condition = { StringEquals = { "iam:AWSServiceName" = ["ecs.amazonaws.com", "rds.amazonaws.com", "elasticache.amazonaws.com", "elasticloadbalancing.amazonaws.com", "ecs.application-autoscaling.amazonaws.com"] } }
    },
    {
      Sid      = "IamRead"
      Effect   = "Allow"
      Action   = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:ListInstanceProfilesForRole", "iam:GetPolicy", "iam:GetPolicyVersion", "iam:GetOpenIDConnectProvider"]
      Resource = ["${local.iam_prefix}:role/adpilot/*", "${local.iam_prefix}:policy/adpilot/*", "${local.iam_prefix}:oidc-provider/${local.oidc_host}", "arn:${local.partition}:iam::aws:policy/*"]
    },
    # ------------------------------------------------------------ explicit denies
    { Sid = "DenyBoundaryRemoval", Effect = "Deny", Action = "iam:DeleteRolePermissionsBoundary", Resource = "*" },
    {
      Sid       = "DenyRoleWritesWithoutStagingBoundary"
      Effect    = "Deny"
      Action    = ["iam:CreateRole", "iam:PutRolePermissionsBoundary", "iam:PutRolePolicy", "iam:AttachRolePolicy"]
      Resource  = "*"
      Condition = { StringNotEquals = { "iam:PermissionsBoundary" = local.boundary_arn } }
    },
    {
      Sid    = "DenyTamperingWithBootstrapIdentity"
      Effect = "Deny"
      Action = ["iam:Create*", "iam:Delete*", "iam:Update*", "iam:Put*", "iam:Attach*", "iam:Detach*", "iam:Tag*", "iam:Untag*",
        "iam:SetDefaultPolicyVersion", "iam:AddClientIDToOpenIDConnectProvider", "iam:RemoveClientIDFromOpenIDConnectProvider",
      "iam:UpdateOpenIDConnectProviderThumbprint"]
      Resource = concat(local.bootstrap_roles, local.bootstrap_policys, ["${local.iam_prefix}:oidc-provider/*"])
    },
    {
      Sid    = "DenyStateBucketAdministration"
      Effect = "Deny"
      Action = ["s3:DeleteBucket", "s3:DeleteBucketPolicy", "s3:PutBucketPolicy", "s3:PutBucketVersioning", "s3:PutEncryptionConfiguration",
        "s3:PutLifecycleConfiguration", "s3:PutBucketPublicAccessBlock", "s3:PutBucketAcl", "s3:PutBucketOwnershipControls",
      "s3:DeleteObjectVersion", "s3:PutObjectAcl"]
      Resource = [local.state_bucket_arn, "${local.state_bucket_arn}/*"]
    },
    {
      Sid    = "DenyStateKeyAdministration"
      Effect = "Deny"
      Action = ["kms:PutKeyPolicy", "kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:DisableKeyRotation", "kms:CreateGrant",
      "kms:RevokeGrant", "kms:RetireGrant", "kms:UpdateAlias", "kms:DeleteAlias", "kms:TagResource", "kms:UntagResource"]
      Resource = var.state_kms_key_arn
    },
  ]
  apply_iam_sids = ["RoleWritesRequireBoundary", "AttachOnlyEcsExecutionManagedPolicy", "ManageStagingRoles",
    "PassEcsTaskRoles", "PassFlowLogsRole", "ServiceLinkedRoles", "IamRead", "DenyBoundaryRemoval", "DenyRoleWritesWithoutStagingBoundary",
  "DenyTamperingWithBootstrapIdentity", "DenyStateBucketAdministration", "DenyStateKeyAdministration"]
  apply_policies = {
    resources = jsonencode({
      Version   = "2012-10-17"
      Statement = [for s in local.apply_statements : s if !contains(local.apply_iam_sids, s.Sid)]
    })
    iam_and_guardrails = jsonencode({
      Version   = "2012-10-17"
      Statement = [for s in local.apply_statements : s if contains(local.apply_iam_sids, s.Sid)]
    })
  }
}

# Route 53: only when a real staging hosted zone exists. Without one (no domain yet) neither CI
# role gets ANY Route 53 permission — never a wildcard zone. Supplying the zone id later and
# re-applying bootstrap adds exactly that zone (plan: read; apply: read + record changes).
locals {
  route53_zone_ids = compact([var.staging_route53_zone_id]) # zero or one id
  route53_plan_statements = [for z in local.route53_zone_ids : {
    Sid      = "Route53StagingZone"
    Effect   = "Allow"
    Action   = ["route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"]
    Resource = ["arn:${local.partition}:route53:::hostedzone/${z}", "arn:${local.partition}:route53:::change/*"]
  }]
  route53_apply_statements = [for z in local.route53_zone_ids : {
    Sid      = "Route53StagingZone"
    Effect   = "Allow"
    Action   = ["route53:ChangeResourceRecordSets", "route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"]
    Resource = ["arn:${local.partition}:route53:::hostedzone/${z}", "arn:${local.partition}:route53:::change/*"]
  }]
}
