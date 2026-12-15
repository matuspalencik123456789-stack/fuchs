module "network" {
  source                   = "../../modules/network"
  name                     = local.name
  cidr                     = "10.40.0.0/16"
  az_count                 = 2
  nat_gateway              = var.task_networking == "nat"
  single_nat_gateway       = true # staging cost trade-off: one NAT gateway (~40 USD/month + traffic)
  logs_kms_key_arn         = aws_kms_key.data.arn
  iam_path                 = local.iam_path
  permissions_boundary_arn = local.permissions_boundary_arn
}

# --------------------------------------------------------------- security groups
# Least-privilege, reference-based rules. Port 443 egress to the internet is needed for
# ECR, Secrets Manager, CloudWatch Logs and (from M1) model providers — no interface
# endpoints in staging to keep cost down (~7 USD/month per endpoint per AZ).
# With task_networking = "public" the tasks have public IPv4 addresses: these rules are then
# the ONLY inbound control, and none of them allows traffic from the internet to a task
# (internet -> ALB only; ALB -> web/keycloak; tier-to-tier by security-group reference).
locals {
  security_groups = ["alb", "web", "api", "worker", "keycloak", "jobs", "db", "cache"]
}

resource "aws_security_group" "this" {
  for_each    = toset(local.security_groups)
  name        = "${local.name}-${each.key}"
  description = "${local.name} ${each.key}"
  vpc_id      = module.network.vpc_id
  tags        = { Name = "${local.name}-${each.key}" }
}

locals {
  sg = { for k, v in aws_security_group.this : k => v.id }

  # [source, destination, port] — traffic allowed between tiers
  internal_flows = [
    ["alb", "web", 3000],
    ["alb", "keycloak", 8080],
    ["alb", "keycloak", 9000], # Keycloak management port (health checks)
    ["web", "api", 8000],
    ["web", "cache", 6379],
    ["api", "db", 5432],
    ["api", "cache", 6379],
    ["worker", "db", 5432],
    ["worker", "cache", 6379],
    ["keycloak", "db", 5432],
    ["jobs", "db", 5432],
  ]
  internet_egress = ["web", "api", "worker", "keycloak", "jobs"]
}

resource "aws_vpc_security_group_ingress_rule" "public_https" {
  for_each          = { ipv4 = "0.0.0.0/0" }
  security_group_id = local.sg["alb"]
  cidr_ipv4         = each.value
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
  description       = "HTTPS from the internet"
}

resource "aws_vpc_security_group_ingress_rule" "public_http" {
  security_group_id = local.sg["alb"]
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
  description       = "HTTP (redirected to HTTPS)"
}

resource "aws_vpc_security_group_ingress_rule" "internal" {
  for_each                     = { for f in local.internal_flows : "${f[0]}-${f[1]}-${f[2]}" => f }
  security_group_id            = local.sg[each.value[1]]
  referenced_security_group_id = local.sg[each.value[0]]
  from_port                    = each.value[2]
  to_port                      = each.value[2]
  ip_protocol                  = "tcp"
  description                  = "${each.value[0]} to ${each.value[1]}"
}

resource "aws_vpc_security_group_egress_rule" "internal" {
  for_each                     = { for f in local.internal_flows : "${f[0]}-${f[1]}-${f[2]}" => f }
  security_group_id            = local.sg[each.value[0]]
  referenced_security_group_id = local.sg[each.value[1]]
  from_port                    = each.value[2]
  to_port                      = each.value[2]
  ip_protocol                  = "tcp"
  description                  = "${each.value[0]} to ${each.value[1]}"
}

resource "aws_vpc_security_group_egress_rule" "https_out" {
  for_each          = toset(local.internet_egress)
  security_group_id = local.sg[each.key]
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
  description       = "HTTPS to AWS APIs, IdP, external providers"
}
