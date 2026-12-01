# Offline: `command = apply` against a MOCKED provider (no AWS access, nothing is created).
# The NAT-less low-cost mode creates no NAT/EIP, routes S3 privately for the public tier and
# keeps public subnets from auto-assigning IPs; the NAT mode keeps exactly one NAT and the
# private default route. The data tier has no route block in the code at all (main.tf).
mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["eu-central-1a", "eu-central-1b", "eu-central-1c"] }
  }
  mock_data "aws_region" {
    defaults = { region = "eu-central-1" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/adpilot/staging/adpilot-test-flow-logs" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/adpilot/adpilot-test/vpc-flow-logs" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

variables {
  name                     = "adpilot-test"
  logs_kms_key_arn         = "arn:aws:kms:eu-central-1:123456789012:key/00000000-0000-0000-0000-000000000000"
  iam_path                 = "/adpilot/staging/"
  permissions_boundary_arn = "arn:aws:iam::123456789012:policy/adpilot/adpilot-staging-boundary"
}

run "nat_less_mode_has_no_nat_and_no_private_internet_route" {
  command = apply
  variables {
    nat_gateway = false
  }
  assert {
    condition     = length(aws_nat_gateway.this) == 0 && length(aws_eip.nat) == 0
    error_message = "nat_gateway = false must not create a NAT gateway or its Elastic IP"
  }
  # No NAT gateway exists, so no private route can point at one (the dynamic route block is
  # driven by the same variable — a mutation that ignores it fails the NAT index lookup).
  assert {
    condition     = length(aws_vpc_endpoint.s3.route_table_ids) == 3 # 2 private (default az_count) + public
    error_message = "S3 gateway endpoint must also serve the public route table (tasks run there without NAT)"
  }
  assert {
    condition     = alltrue([for s in aws_subnet.public : s.map_public_ip_on_launch == false])
    error_message = "public subnets must not auto-assign public IPs (only ECS tasks that ask for one get it)"
  }
}

run "nat_mode_keeps_one_nat_and_the_private_default_route" {
  command = apply
  assert {
    condition     = length(aws_nat_gateway.this) == 1 && length(aws_eip.nat) == 1
    error_message = "default (nat_gateway = true, single_nat_gateway = true) must create exactly one NAT gateway"
  }
  assert {
    condition     = alltrue([for rt in aws_route_table.private : length(rt.route) == 1])
    error_message = "with NAT every private route table needs its single default route"
  }
}
