output "web_url" {
  description = "The website. The API Lambda serves the frontend's static export on the same Function URL."
  value       = aws_lambda_function_url.api.function_url
}

output "api_url" {
  description = "The API (Lambda Function URL). Use as BASE_URL for the k6 load test."
  value       = local.api_base_url
}

output "dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards/dashboard/${aws_cloudwatch_dashboard.main.dashboard_name}"
}

output "retrain_queue_url" {
  value = aws_sqs_queue.retrain.url
}

output "retrain_dlq_url" {
  value = aws_sqs_queue.retrain_dlq.url
}

output "model_bucket" {
  value = aws_s3_bucket.models.bucket
}

output "db_cluster_arn" {
  description = "Aurora cluster ARN (private; query it with the RDS Data API or the console's query editor)."
  value       = aws_rds_cluster.main.arn
}
