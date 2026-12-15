variable "name" {
  description = "Service name, e.g. adpilot-staging-api."
  type        = string
}

variable "cluster_arn" {
  type = string
}

variable "image" {
  description = "Full image reference (repository:tag or @digest)."
  type        = string
}

variable "command" {
  type    = list(string)
  default = null
}

variable "cpu" {
  type = number
}

variable "memory" {
  type = number
}

variable "cpu_architecture" {
  type    = string
  default = "X86_64"
}

variable "environment" {
  description = "Plain (non-secret) environment variables."
  type        = map(string)
  default     = {}
}

variable "secrets" {
  description = "Env var name → Secrets Manager valueFrom (ARN, optionally with :json-key::)."
  type        = map(string)
  default     = {}
}

variable "secret_arns" {
  description = "Secret ARNs the execution role may read (the base ARNs of `secrets`)."
  type        = list(string)
  default     = []
}

variable "secrets_kms_key_arns" {
  type    = list(string)
  default = []
}

variable "task_role_policies" {
  description = "Inline policies for the task (application) role: name => policy JSON. Keys must be static strings (plan-time known); {} = no AWS permissions."
  type        = map(string)
  default     = {}
}

variable "subnet_ids" {
  type = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "desired_count" {
  type    = number
  default = 1
}

variable "is_service" {
  description = "false = only a task definition (one-off tasks such as migrations)."
  type        = bool
  default     = true
}

variable "container_port" {
  type    = number
  default = null
}

variable "extra_ports" {
  description = "Additional container ports (e.g. a management/health port)."
  type        = list(number)
  default     = []
}

variable "target_group_arn" {
  type    = string
  default = null
}

variable "health_check_grace_period_seconds" {
  type    = number
  default = 60
}

variable "service_connect_namespace_arn" {
  type    = string
  default = null
}

variable "service_connect_server" {
  description = "Expose this service in Service Connect under this DNS name (null = client only)."
  type        = string
  default     = null
}

variable "assign_public_ip" {
  description = "Public IPv4 on the task ENI (only for public subnets without NAT). Ingress is still limited by the security groups."
  type        = bool
  default     = false
}

variable "capacity_provider" {
  type    = string
  default = "FARGATE"
  validation {
    condition     = contains(["FARGATE", "FARGATE_SPOT"], var.capacity_provider)
    error_message = "FARGATE or FARGATE_SPOT."
  }
}

variable "readonly_root_filesystem" {
  type    = bool
  default = true
}

variable "writable_paths" {
  description = "Container paths backed by ephemeral task storage when the root FS is read-only."
  type        = list(string)
  default     = ["/tmp"]
}

variable "container_health_check" {
  description = "Command for the container health check (CMD-SHELL form) or null."
  type        = string
  default     = null
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "logs_kms_key_arn" {
  type = string
}

variable "enable_execute_command" {
  description = "ECS Exec for break-glass debugging (audited via CloudTrail). Off by default."
  type        = bool
  default     = false
}

variable "stop_timeout" {
  description = "Seconds between SIGTERM and SIGKILL (workers need time to finish a step)."
  type        = number
  default     = 30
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
