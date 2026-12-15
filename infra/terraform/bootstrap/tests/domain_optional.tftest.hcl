# Bootstrap must work without a domain: the whole stack is planned (mocked provider, no AWS
# credentials, nothing created) with and without a staging hosted zone.
mock_provider "aws" {
  override_during = plan
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012", arn = "arn:aws:iam::123456789012:user/test", user_id = "TEST" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-central-1:123456789012:key/state", key_id = "state" }
  }
  mock_resource "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
  }
  mock_resource "aws_iam_policy" {
    defaults = { arn = "arn:aws:iam::123456789012:policy/adpilot/mock" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/adpilot/mock" }
  }
}

variables {
  state_bucket_name = "adpilot-tfstate-123456789012"
  trusted_branch    = "main"
  # staging_route53_zone_id deliberately NOT set: owning a domain is not a bootstrap prerequisite
}

run "bootstrap_without_a_domain" {
  command = plan
  assert {
    condition     = var.staging_route53_zone_id == ""
    error_message = "The zone id must default to empty."
  }
  assert {
    condition     = alltrue([for k, doc in output.policy_documents : !strcontains(doc, "route53")])
    error_message = "Without a zone, no bootstrap IAM document may grant any Route 53 access."
  }
  assert {
    condition     = strcontains(output.policy_documents.trust_plan, "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:ref:refs/heads/main")
    error_message = "The rest of bootstrap (exact OIDC trust) is unaffected."
  }
  # The planned RESOURCES (what bootstrap would actually create), not only the outputs.
  assert {
    condition = alltrue([for doc in concat(
      [for p in aws_iam_policy.apply_staging : p.policy],
      [aws_iam_policy.plan_read.policy, aws_iam_policy.state_plan.policy, aws_iam_policy.state_apply.policy,
        aws_iam_policy.staging_boundary.policy, aws_iam_role.terraform_plan.assume_role_policy,
      aws_iam_role.terraform_apply_staging.assume_role_policy, aws_s3_bucket_policy.state.policy],
    ) : !strcontains(doc, "route53")])
    error_message = "No planned IAM policy, trust policy or bucket policy may mention Route 53 without a zone."
  }
  assert {
    condition     = length(aws_iam_policy.apply_staging) == 2 && length(aws_iam_role_policy_attachment.plan) == 2 && length(aws_iam_role_policy_attachment.apply) == 3
    error_message = "The role/policy layout must not change with the zone setting."
  }
}

run "bootstrap_with_a_zone" {
  command = plan
  variables {
    staging_route53_zone_id = "Z0123456789ABCDEFGHIJ"
  }
  assert {
    condition     = strcontains(output.policy_documents.plan_read, "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ") && !strcontains(output.policy_documents.plan_read, "ChangeResourceRecordSets")
    error_message = "Plan role: read-only access to exactly the given zone."
  }
  assert {
    condition     = strcontains(output.policy_documents.apply_resources, "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ") && strcontains(output.policy_documents.apply_resources, "route53:ChangeResourceRecordSets")
    error_message = "Apply role: record changes on exactly the given zone."
  }
  assert {
    condition     = !strcontains(output.policy_documents.plan_read, "hostedzone/*") && !strcontains(output.policy_documents.apply_resources, "hostedzone/*")
    error_message = "Never a wildcard hosted zone."
  }
  # Planned resources: Route 53 only in the plan-read and apply-resources policies, exact zone.
  assert {
    condition = [for s in jsondecode(aws_iam_policy.plan_read.policy).Statement : {
      a = toset(flatten([s.Action])), r = flatten([s.Resource]) } if anytrue([for a in flatten([s.Action]) : startswith(a, "route53:")])
      ] == [{
        a = toset(["route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"])
        r = ["arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ", "arn:aws:route53:::change/*"]
    }]
    error_message = "Planned plan-read policy: exactly one read-only statement on exactly the given zone."
  }
  assert {
    condition = [for s in jsondecode(aws_iam_policy.apply_staging["resources"].policy).Statement : {
      a = toset(flatten([s.Action])), r = flatten([s.Resource]) } if anytrue([for a in flatten([s.Action]) : startswith(a, "route53:")])
      ] == [{
        a = toset(["route53:ChangeResourceRecordSets", "route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource", "route53:GetChange"])
        r = ["arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ", "arn:aws:route53:::change/*"]
    }]
    error_message = "Planned apply-resources policy: exactly one statement on exactly the given zone."
  }
  assert {
    condition = alltrue([for doc in [aws_iam_policy.apply_staging["iam-and-guardrails"].policy, aws_iam_policy.state_plan.policy,
      aws_iam_policy.state_apply.policy, aws_iam_policy.staging_boundary.policy, aws_iam_role.terraform_plan.assume_role_policy,
    aws_iam_role.terraform_apply_staging.assume_role_policy, aws_s3_bucket_policy.state.policy] : !strcontains(doc, "route53")])
    error_message = "Route 53 must not appear in any other planned policy (guardrails, state, boundary, trust, bucket)."
  }
}
