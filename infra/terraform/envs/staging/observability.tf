# CloudWatch: container logs (per-service log groups, KMS-encrypted, in the ecs_service
# module), RDS logs, alarms → SNS (KMS-encrypted) → e-mail, monthly cost budget.
resource "aws_sns_topic" "alarms" {
  name              = "${local.name}-alarms"
  kms_master_key_id = aws_kms_key.data.arn
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

locals {
  alarm_actions = [aws_sns_topic.alarms.arn]
  services      = { web = module.web.service_name, api = module.api.service_name, worker = module.worker.service_name, keycloak = module.keycloak.service_name }
}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "${local.name}-alb-target-5xx"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "unhealthy_targets" {
  for_each            = { web = aws_lb_target_group.web.arn_suffix, keycloak = aws_lb_target_group.keycloak.arn_suffix }
  alarm_name          = "${local.name}-${each.key}-unhealthy"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "UnHealthyHostCount"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix, TargetGroup = each.value }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 5
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "service_cpu" {
  for_each            = local.services
  alarm_name          = "${local.name}-${each.key}-cpu-high"
  namespace           = "AWS/ECS"
  metric_name         = "CPUUtilization"
  dimensions          = { ClusterName = aws_ecs_cluster.this.name, ServiceName = each.value }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 85
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "rds" {
  for_each = {
    cpu     = { metric = "CPUUtilization", threshold = 80, op = "GreaterThanThreshold" }
    storage = { metric = "FreeStorageSpace", threshold = 2147483648, op = "LessThanThreshold" }
    memory  = { metric = "FreeableMemory", threshold = 134217728, op = "LessThanThreshold" }
  }
  alarm_name          = "${local.name}-rds-${each.key}"
  namespace           = "AWS/RDS"
  metric_name         = each.value.metric
  dimensions          = { DBInstanceIdentifier = aws_db_instance.this.identifier }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = each.value.threshold
  comparison_operator = each.value.op
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "cache_memory" {
  alarm_name          = "${local.name}-cache-memory"
  namespace           = "AWS/ElastiCache"
  metric_name         = "DatabaseMemoryUsagePercentage"
  dimensions          = { ReplicationGroupId = aws_elasticache_replication_group.this.id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = local.alarm_actions
}

# ------------------------------------------------------------ queue / workflow health
# Metrics are emitted by the worker as CloudWatch EMF (backend/src/adpilot/core/queue_metrics.py,
# task platform.emit_queue_metrics, every minute). If no worker runs, nothing is emitted: the
# worker-liveness alarm therefore treats missing data as breaching. Thresholds are staging
# starting points, to be tuned with the staging load test (docs/architecture/spikes/).
# Counts are per one-minute window and emitted once per window; `Maximum` (not `Sum`) keeps a
# re-delivered duplicate of the same window from doubling a value. No PutMetricData permission
# is involved: CloudWatch extracts EMF from the worker's log stream (logs:PutLogEvents only).
locals {
  queue_alarms = {
    oldest-queued-job-age = {
      metric  = "OldestQueuedJobAgeSeconds", statistic = "Maximum", threshold = 300, op = "GreaterThanThreshold",
      periods = 3, missing = "notBreaching", description = "A runnable job has waited > 5 min (backlog or no capacity)."
    }
    queue-depth = {
      metric  = "QueuedJobs", statistic = "Maximum", threshold = 500, op = "GreaterThanThreshold",
      periods = 5, missing = "notBreaching", description = "More than 500 runnable jobs for 5 min."
    }
    stalled-jobs = {
      metric  = "StalledJobs", statistic = "Maximum", threshold = 0, op = "GreaterThanThreshold",
      periods = 3, missing = "notBreaching", description = "Jobs held by workers without a heartbeat for 3 min (retry_stalled_jobs not recovering)."
    }
    failed-jobs = {
      metric  = "FailedJobs", statistic = "Maximum", threshold = 5, op = "GreaterThanThreshold",
      periods = 5, missing = "notBreaching", description = "More than 5 jobs failed permanently per minute for 5 min."
    }
    workflow-failures = {
      metric  = "WorkflowRunsFailed", statistic = "Maximum", threshold = 3, op = "GreaterThanThreshold",
      periods = 5, missing = "notBreaching", description = "More than 3 workflow runs failed per minute for 5 min."
    }
    job-start-latency = {
      metric  = "JobStartLatencyP95Seconds", statistic = "Maximum", threshold = 60, op = "GreaterThanThreshold",
      periods = 5, missing = "notBreaching", description = "p95 enqueue-to-start latency above 60 s for 5 min."
    }
    no-active-worker = {
      metric  = "ActiveWorkers", statistic = "Minimum", threshold = 1, op = "LessThanThreshold",
      periods = 3, missing = "breaching", description = "No worker heartbeat (or no metrics at all) for 3 min."
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "queue" {
  for_each            = local.queue_alarms
  alarm_name          = "${local.name}-queue-${each.key}"
  alarm_description   = each.value.description
  namespace           = "ADPILOT/Queue"
  metric_name         = each.value.metric
  dimensions          = { Environment = var.environment }
  statistic           = each.value.statistic
  period              = 60
  evaluation_periods  = each.value.periods
  threshold           = each.value.threshold
  comparison_operator = each.value.op
  treat_missing_data  = each.value.missing
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# Account-wide on purpose: the AWS account is dedicated to ADPILOT staging and its spend limit is
# an account-wide credit balance. A tag filter would silently see nothing until the
# `Environment` cost-allocation tag is activated in Billing (and never sees untagged spend such
# as data transfer). Credits/refunds are NOT netted out — otherwise a credit-funded account
# shows ~0 USD and the alerts never fire.
resource "aws_budgets_budget" "monthly" {
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  cost_types {
    include_credit = false
    include_refund = false
  }
  dynamic "notification" {
    for_each = var.alarm_email == "" ? {} : {
      actual_50    = { threshold = 50, type = "ACTUAL" }
      actual_80    = { threshold = 80, type = "ACTUAL" }
      forecast_100 = { threshold = 100, type = "FORECASTED" }
    }
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_email_addresses = [var.alarm_email]
    }
  }
}
