# Offline policy tests for modules/ci_iam_policies (no providers, exact inputs).
variables {
  account_id              = "123456789012"
  region                  = "eu-central-1"
  oidc_provider_arn       = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
  branch_subject          = "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:ref:refs/heads/main"
  environment_subject     = "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:environment:staging"
  state_bucket_name       = "adpilot-tfstate-123456789012"
  staging_state_key       = "staging/terraform.tfstate"
  state_kms_key_arn       = "arn:aws:kms:eu-central-1:123456789012:key/state-key"
  staging_route53_zone_id = "Z0000000000000000000"
}

run "trust_policies_use_exact_immutable_subjects" {
  command = plan
  assert {
    condition     = jsondecode(output.trust_plan).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:ref:refs/heads/main"
    error_message = "plan role must trust exactly the protected branch with the immutable subject"
  }
  assert {
    condition     = jsondecode(output.trust_apply).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:environment:staging"
    error_message = "apply role must trust exactly the staging environment subject"
  }
  assert {
    condition = alltrue([for doc in [output.trust_plan, output.trust_apply] :
      !strcontains(doc, "StringLike") && !strcontains(doc, "*") && !strcontains(doc, ":pull_request")
    ])
    error_message = "no wildcard, StringLike or pull_request subject may be trusted"
  }
  assert {
    condition     = jsondecode(output.trust_plan).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
    error_message = "audience must be pinned"
  }
}

run "state_permissions_are_split" {
  command = plan
  assert {
    # plan: GetObject only on the state object
    condition = alltrue([for s in jsondecode(output.state_plan).Statement :
      !(contains(flatten([s.Resource]), "arn:aws:s3:::adpilot-tfstate-123456789012/staging/terraform.tfstate") &&
      (contains(flatten([s.Action]), "s3:PutObject") || contains(flatten([s.Action]), "s3:DeleteObject")))
    ])
    error_message = "plan role must not write or delete the state object"
  }
  assert {
    condition = alltrue([for s in jsondecode(output.state_apply).Statement :
      !(contains(flatten([s.Resource]), "arn:aws:s3:::adpilot-tfstate-123456789012/staging/terraform.tfstate") &&
      contains(flatten([s.Action]), "s3:DeleteObject"))
    ])
    error_message = "apply role must not delete the state object"
  }
  assert {
    condition = anytrue([for s in jsondecode(output.state_apply).Statement :
      contains(flatten([s.Resource]), "arn:aws:s3:::adpilot-tfstate-123456789012/staging/terraform.tfstate") &&
      contains(flatten([s.Action]), "s3:PutObject")
    ])
    error_message = "apply role must be able to write state"
  }
  assert {
    condition = alltrue([for d in [output.state_plan, output.state_apply] :
      anytrue([for s in jsondecode(d).Statement :
        s.Resource == "arn:aws:s3:::adpilot-tfstate-123456789012/staging/terraform.tfstate.tflock" &&
        length(setsubtract(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], flatten([s.Action]))) == 0
      ])
    ])
    error_message = "both roles need Get/Put/Delete on the .tflock object for S3-native locking"
  }
  assert {
    condition     = !strcontains(output.state_plan, "adpilot-tfstate-123456789012/*\"") && !strcontains(output.state_apply, "adpilot-tfstate-123456789012/*\"")
    error_message = "no bucket-wide object access"
  }
}

run "plan_role_is_scoped_read_only" {
  command = plan
  assert {
    condition = alltrue([for s in jsondecode(output.plan_read).Statement :
      s.Effect == "Allow" && alltrue([for a in flatten([s.Action]) :
        can(regex(":(Describe|Get|List|View)", a))
      ])
    ])
    error_message = "plan policy may only contain read actions"
  }
  assert {
    condition     = !strcontains(output.plan_read, "\"s3:GetObject\"") && !strcontains(output.plan_read, "ReadOnlyAccess")
    error_message = "plan role must not read arbitrary S3 objects"
  }
}

run "apply_role_cannot_escalate" {
  command = plan
  assert {
    condition = anytrue([for s in jsondecode(output.apply).Statement :
      s.Effect == "Allow" && contains(flatten([s.Action]), "iam:CreateRole") &&
      s.Condition.StringEquals["iam:PermissionsBoundary"] == "arn:aws:iam::123456789012:policy/adpilot/adpilot-staging-boundary"
    ])
    error_message = "CreateRole must require the staging permissions boundary"
  }
  assert {
    condition = alltrue([for sid in ["DenyBoundaryRemoval", "DenyRoleWritesWithoutStagingBoundary", "DenyTamperingWithBootstrapIdentity", "DenyStateBucketAdministration", "DenyStateKeyAdministration"] :
      anytrue([for s in jsondecode(output.apply).Statement : s.Sid == sid && s.Effect == "Deny"])
    ])
    error_message = "all explicit deny guard rails must be present"
  }
  assert {
    condition = alltrue([for s in jsondecode(output.apply).Statement :
      s.Effect != "Allow" || !contains(flatten([s.Action]), "iam:PassRole") || (
        # only the ECS task/execution roles (to ECS) or the flow-logs role (to VPC Flow Logs)
        (
          flatten([s.Resource]) == ["arn:aws:iam::123456789012:role/adpilot/staging/adpilot-staging-*-exec", "arn:aws:iam::123456789012:role/adpilot/staging/adpilot-staging-*-task"]
          && s.Condition.StringEquals["iam:PassedToService"] == "ecs-tasks.amazonaws.com"
          ) || (
          flatten([s.Resource]) == ["arn:aws:iam::123456789012:role/adpilot/staging/adpilot-staging-vpc-flow-logs"]
          && s.Condition.StringEquals["iam:PassedToService"] == "vpc-flow-logs.amazonaws.com"
        )
      )
    ])
    error_message = "PassRole only for staging roles and only to named services"
  }
  assert {
    condition = alltrue([for s in jsondecode(output.apply).Statement :
      s.Effect != "Allow" || !anytrue([for r in flatten([s.Resource]) : strcontains(r, "adpilot-tfstate")])
    ])
    error_message = "apply role must not be granted anything on the state bucket outside the state policy"
  }
  assert {
    condition = alltrue([for s in jsondecode(output.apply).Statement :
      s.Effect != "Allow" || !contains(flatten([s.Action]), "iam:*")
    ])
    error_message = "no iam:* grants"
  }
}

run "boundary_grants_no_iam_writes" {
  command = plan
  assert {
    condition = alltrue([for s in jsondecode(output.staging_boundary).Statement :
      alltrue([for a in flatten([s.Action]) : !startswith(a, "iam:") || a == "iam:PassRole"])
    ])
    error_message = "roles created by the staging stack must not be able to modify IAM"
  }
}

run "rejects_wildcard_subjects" {
  command = plan
  variables {
    branch_subject = "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:*"
  }
  expect_failures = [var.branch_subject]
}

run "every_managed_policy_fits_iam_size_limit" {
  command = plan
  assert {
    condition     = alltrue([for k, n in output.managed_policy_sizes : n <= 6144])
    error_message = "A managed policy exceeds IAM's 6,144-character limit: ${jsonencode(output.managed_policy_sizes)}"
  }
  assert {
    condition     = length(jsondecode(output.apply_resources).Statement) + length(jsondecode(output.apply_iam_and_guardrails).Statement) == length(jsondecode(output.apply).Statement)
    error_message = "The split apply policies must together contain every statement exactly once."
  }
}

# ---------------------------------------------------------------- Route 53 is optional
run "no_route53_permissions_without_a_zone" {
  command = plan
  variables {
    staging_route53_zone_id = ""
  }
  assert {
    condition = alltrue([for doc in [output.plan_read, output.apply_resources, output.apply_iam_and_guardrails, output.staging_boundary] :
      !strcontains(doc, "route53")
    ])
    error_message = "Without a hosted zone no CI document may mention Route 53 (no wildcard fallback)."
  }
  assert {
    condition     = alltrue([for k, n in output.managed_policy_sizes : n <= 6144])
    error_message = "Managed policy size limit must hold without the Route 53 statements too."
  }
}

run "route53_scoped_to_the_exact_zone" {
  command = plan
  variables {
    staging_route53_zone_id = "Z0123456789ABCDEFGHIJ"
  }
  assert {
    condition = [for s in jsondecode(output.plan_read).Statement : {
      a = toset(flatten([s.Action])), r = flatten([s.Resource]) } if anytrue([for a in flatten([s.Action]) : startswith(a, "route53:")])
      ] == [{
        a = toset(["route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"])
        r = ["arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ", "arn:aws:route53:::change/*"]
    }]
    error_message = "Plan role: exactly one read-only Route 53 statement on exactly the given zone."
  }
  assert {
    condition = [for s in jsondecode(output.apply).Statement : {
      a = toset(flatten([s.Action])), r = flatten([s.Resource]) } if anytrue([for a in flatten([s.Action]) : startswith(a, "route53:")])
      ] == [{
        a = toset(["route53:ChangeResourceRecordSets", "route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"])
        r = ["arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ", "arn:aws:route53:::change/*"]
    }]
    error_message = "Apply role: exactly one Route 53 statement on exactly the given zone."
  }
  assert {
    condition     = !strcontains(output.plan_read, "route53:*") && !strcontains(output.apply, "route53:*") && !strcontains(output.plan_read, "hostedzone/*") && !strcontains(output.apply, "hostedzone/*")
    error_message = "No Route 53 action or zone wildcard."
  }
}

run "rejects_wildcard_zone_id" {
  command = plan
  variables {
    staging_route53_zone_id = "*"
  }
  expect_failures = [var.staging_route53_zone_id]
}

run "rejects_prefixed_zone_id" {
  command = plan
  variables {
    staging_route53_zone_id = "hostedzone/Z0123456789ABCDEFGHIJ"
  }
  expect_failures = [var.staging_route53_zone_id]
}

run "rejects_partial_wildcard_zone_id" {
  command = plan
  variables {
    staging_route53_zone_id = "Z0123*"
  }
  expect_failures = [var.staging_route53_zone_id]
}
