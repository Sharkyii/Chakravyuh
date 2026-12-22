# CloudWatch logs, metrics, alarms and a dashboard.
#
# Logs:    each Lambda writes to its own log group (stdout/stderr).
# Metrics: AWS/Lambda, AWS/SQS and AWS/RDS (Aurora) built-ins, plus custom metrics in
#          the "Chakravyuh" namespace that web/metrics.py emits through the
#          Embedded Metric Format (TransactionsScored by RiskLevel,
#          ScoringLatency, RateLimited, RateLimiterErrors, RetrainJobsQueued,
#          RetrainJobs by Outcome, RetrainDuration).
# Alarms:  notify the SNS topic below (email subscription if alarm_email set).

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${local.name}-api"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/aws/lambda/${local.name}-retrain-worker"
  retention_in_days = var.log_retention_days
}

resource "aws_sns_topic" "alarms" {
  name = "${local.name}-alarms"
}

resource "aws_sns_topic_subscription" "alarm_email" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

locals {
  alarm_actions = [aws_sns_topic.alarms.arn]

  alarms = {
    api-5xx = {
      description = "API returned 5xx responses."
      namespace   = "AWS/Lambda"
      metric      = "Url5xxCount"
      dimensions  = { FunctionName = aws_lambda_function.api.function_name }
      statistic   = "Sum"
      period      = 300
      evaluations = 1
      threshold   = 5
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    api-errors = {
      description = "API Lambda invocations failed (crash, timeout, out of memory)."
      namespace   = "AWS/Lambda"
      metric      = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.api.function_name }
      statistic   = "Sum"
      period      = 300
      evaluations = 1
      threshold   = 1
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    api-throttles = {
      description = "API Lambda throttled: account concurrency limit reached."
      namespace   = "AWS/Lambda"
      metric      = "Throttles"
      dimensions  = { FunctionName = aws_lambda_function.api.function_name }
      statistic   = "Sum"
      period      = 300
      evaluations = 1
      threshold   = 1
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    worker-errors = {
      description = "A retrain job failed (it will be retried, then dead-lettered)."
      namespace   = "AWS/Lambda"
      metric      = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.worker.function_name }
      statistic   = "Sum"
      period      = 300
      evaluations = 1
      threshold   = 1
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    retrain-dlq = {
      description = "A retrain job exhausted its retries and is in the dead-letter queue."
      namespace   = "AWS/SQS"
      metric      = "ApproximateNumberOfMessagesVisible"
      dimensions  = { QueueName = aws_sqs_queue.retrain_dlq.name }
      statistic   = "Maximum"
      period      = 300
      evaluations = 1
      threshold   = 1
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    rate-limiter-errors = {
      description = "Upstash rate limiter unreachable; /api/analyze is failing open (unthrottled)."
      namespace   = "Chakravyuh"
      metric      = "RateLimiterErrors"
      dimensions  = {}
      statistic   = "Sum"
      period      = 300
      evaluations = 1
      threshold   = 5
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    db-cpu = {
      description = "Postgres CPU above 80% for 15 minutes."
      namespace   = "AWS/RDS"
      metric      = "CPUUtilization"
      dimensions  = { DBClusterIdentifier = aws_rds_cluster.main.cluster_identifier }
      statistic   = "Average"
      period      = 300
      evaluations = 3
      threshold   = 80
      comparison  = "GreaterThanThreshold"
    }
    db-capacity = {
      description = "Aurora pinned at its maximum ACUs for 15 minutes."
      namespace   = "AWS/RDS"
      metric      = "ServerlessDatabaseCapacity"
      dimensions  = { DBClusterIdentifier = aws_rds_cluster.main.cluster_identifier }
      statistic   = "Average"
      period      = 300
      evaluations = 3
      threshold   = var.db_max_acu
      comparison  = "GreaterThanOrEqualToThreshold"
    }
    db-connections = {
      description = "Postgres connections near the instance limit."
      namespace   = "AWS/RDS"
      metric      = "DatabaseConnections"
      dimensions  = { DBClusterIdentifier = aws_rds_cluster.main.cluster_identifier }
      statistic   = "Maximum"
      period      = 300
      evaluations = 1
      threshold   = 60
      comparison  = "GreaterThanThreshold"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each = local.alarms

  alarm_name          = "${local.name}-${each.key}"
  alarm_description   = each.value.description
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  period              = each.value.period
  evaluation_periods  = each.value.evaluations
  threshold           = each.value.threshold
  comparison_operator = each.value.comparison
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "api_latency_p95" {
  alarm_name          = "${local.name}-api-latency-p95"
  alarm_description   = "API p95 duration above 10 s for 15 minutes."
  namespace           = "AWS/Lambda"
  metric_name         = "Duration"
  dimensions          = { FunctionName = aws_lambda_function.api.function_name }
  extended_statistic  = "p95"
  period              = 300
  evaluation_periods  = 3
  threshold           = 10000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

locals {
  api_fn    = aws_lambda_function.api.function_name
  worker_fn = aws_lambda_function.worker.function_name
  db_id     = aws_rds_cluster.main.cluster_identifier

  dashboard_widgets = [
    { title = "API requests and errors", metrics = [
      ["AWS/Lambda", "UrlRequestCount", "FunctionName", local.api_fn, { stat = "Sum" }],
      ["AWS/Lambda", "Url4xxCount", "FunctionName", local.api_fn, { stat = "Sum" }],
      ["AWS/Lambda", "Url5xxCount", "FunctionName", local.api_fn, { stat = "Sum" }],
      ["AWS/Lambda", "Throttles", "FunctionName", local.api_fn, { stat = "Sum" }],
    ] },
    { title = "API duration (ms)", metrics = [
      ["AWS/Lambda", "Duration", "FunctionName", local.api_fn, { stat = "p50" }],
      ["AWS/Lambda", "Duration", "FunctionName", local.api_fn, { stat = "p95" }],
      ["AWS/Lambda", "Duration", "FunctionName", local.api_fn, { stat = "p99" }],
    ] },
    { title = "Transactions scored by risk level", metrics = [
      ["Chakravyuh", "TransactionsScored", "RiskLevel", "LOW", { stat = "Sum" }],
      ["Chakravyuh", "TransactionsScored", "RiskLevel", "MEDIUM", { stat = "Sum" }],
      ["Chakravyuh", "TransactionsScored", "RiskLevel", "HIGH", { stat = "Sum" }],
      ["Chakravyuh", "TransactionsScored", "RiskLevel", "CRITICAL", { stat = "Sum" }],
    ] },
    { title = "Model scoring latency (ms)", metrics = [
      ["Chakravyuh", "ScoringLatency", { stat = "p50" }],
      ["Chakravyuh", "ScoringLatency", { stat = "p95" }],
    ] },
    { title = "Rate limiting", metrics = [
      ["Chakravyuh", "RateLimited", { stat = "Sum" }],
      ["Chakravyuh", "RateLimiterErrors", { stat = "Sum" }],
    ] },
    { title = "Retrain jobs", metrics = [
      ["Chakravyuh", "RetrainJobsQueued", { stat = "Sum" }],
      ["Chakravyuh", "RetrainJobs", "Outcome", "succeeded", { stat = "Sum" }],
      ["Chakravyuh", "RetrainJobs", "Outcome", "rejected", { stat = "Sum" }],
      ["Chakravyuh", "RetrainJobs", "Outcome", "no_feedback", { stat = "Sum" }],
      ["Chakravyuh", "RetrainJobs", "Outcome", "failed", { stat = "Sum" }],
    ] },
    { title = "Retrain queue and dead-letter queue", metrics = [
      ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.retrain.name, { stat = "Maximum" }],
      ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.retrain_dlq.name, { stat = "Maximum" }],
      ["AWS/Lambda", "Errors", "FunctionName", local.worker_fn, { stat = "Sum" }],
    ] },
    { title = "Postgres", metrics = [
      ["AWS/RDS", "CPUUtilization", "DBClusterIdentifier", local.db_id, { stat = "Average" }],
      ["AWS/RDS", "DatabaseConnections", "DBClusterIdentifier", local.db_id, { stat = "Maximum" }],
      ["AWS/RDS", "ServerlessDatabaseCapacity", "DBClusterIdentifier", local.db_id, { stat = "Average" }],
    ] },
  ]
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = local.name
  dashboard_body = jsonencode({
    widgets = [
      for i, w in local.dashboard_widgets : {
        type   = "metric"
        x      = (i % 2) * 12
        y      = floor(i / 2) * 6
        width  = 12
        height = 6
        properties = {
          title   = w.title
          region  = var.region
          view    = "timeSeries"
          stacked = false
          period  = 60
          metrics = w.metrics
        }
      }
    ]
  })
}
