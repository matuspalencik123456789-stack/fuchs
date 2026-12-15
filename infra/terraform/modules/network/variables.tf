variable "name" {
  type = string
}

variable "cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "az_count" {
  type    = number
  default = 2
  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "RDS and ALB require at least two AZs."
  }
}

variable "nat_gateway" {
  description = "false = no NAT gateway: the private tier has no internet route (cheapest; workloads needing egress must use the public subnets)."
  type        = bool
  default     = true
}

variable "single_nat_gateway" {
  type    = bool
  default = true
}

variable "logs_kms_key_arn" {
  type = string
}

variable "flow_log_retention_days" {
  type    = number
  default = 30
}

variable "iam_path" {
  description = "IAM path for roles created by this module; the apply role may only manage /adpilot/staging/."
  type        = string
  validation {
    condition     = can(regex("^/adpilot/[a-z0-9-]+/$", var.iam_path))
    error_message = "iam_path must look like /adpilot/<environment>/."
  }
}

variable "permissions_boundary_arn" {
  description = "Permissions boundary (from ../bootstrap) attached to every role this module creates. Required."
  type        = string
  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:policy/adpilot/", var.permissions_boundary_arn))
    error_message = "permissions_boundary_arn must be the ADPILOT boundary policy ARN."
  }
}
