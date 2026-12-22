# Retrain job queue. FIFO with a single message group, so retrains run one
# at a time. A job that fails retrain_max_attempts times moves to the
# dead-letter queue (alarmed in monitoring.tf).

resource "aws_sqs_queue" "retrain_dlq" {
  name                      = "${local.name}-retrain-dlq.fifo"
  fifo_queue                = true
  message_retention_seconds = 1209600 # 14 days, the maximum
}

resource "aws_sqs_queue" "retrain" {
  name       = "${local.name}-retrain.fifo"
  fifo_queue = true

  # Must exceed the worker's timeout, or a job still running becomes visible
  # again and is delivered twice.
  visibility_timeout_seconds = var.worker_timeout_s + 60
  message_retention_seconds  = 86400

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.retrain_dlq.arn
    maxReceiveCount     = var.retrain_max_attempts
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "retrain_dlq" {
  queue_url = aws_sqs_queue.retrain_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.retrain.arn]
  })
}
