# --- shared ------------------------------------------------------------------

locals {
  # Lambda's filesystem is read-only apart from /tmp.
  common_env = {
    DB_CLUSTER_ARN         = aws_rds_cluster.main.arn
    DB_SECRET_ARN          = local.db_secret_arn
    DB_NAME                = aws_rds_cluster.main.database_name
    MODEL_BUCKET           = aws_s3_bucket.models.bucket
    CHAKRAVYUH_MODELS_DIR  = "/tmp/models"
    CHAKRAVYUH_REPORTS_DIR = "/tmp/reports"
    MPLCONFIGDIR           = "/tmp/matplotlib"
    NUMBA_CACHE_DIR        = "/tmp/numba"
    MLFLOW_TRACKING_URI    = "sqlite:////tmp/mlflow.db"
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# --- API -----------------------------------------------------------------------

resource "aws_iam_role" "api" {
  name               = "${local.name}-api"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# CloudWatch Logs: write this function's log group.
resource "aws_iam_role_policy_attachment" "api_logs" {
  role       = aws_iam_role.api.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "api" {
  source_policy_documents = [data.aws_iam_policy_document.data_api.json]

  statement {
    sid       = "ReadModels"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.models.arn}/models/*"]
  }
  statement {
    sid       = "ListModels"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.models.arn]
  }
  statement {
    sid       = "QueueRetrains"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.retrain.arn]
  }
}

resource "aws_iam_role_policy" "api" {
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

resource "aws_lambda_function" "api" {
  function_name = "${local.name}-api"
  role          = aws_iam_role.api.arn
  package_type  = "Image"
  image_uri     = local.backend_image_uri
  architectures = ["x86_64"]
  memory_size   = var.api_memory_mb
  # A cold start (ML imports + model load) runs past Lambda's 10 s init
  # limit and is redone inside the first request, which can take ~60 s.
  timeout = 120

  ephemeral_storage {
    size = 1024
  }


  environment {
    variables = merge(local.common_env, {
      RETRAIN_QUEUE_URL            = aws_sqs_queue.retrain.url
      UPSTASH_REDIS_REST_URL       = var.upstash_redis_rest_url
      UPSTASH_REDIS_REST_TOKEN     = var.upstash_redis_rest_token
      ANALYZE_RATE_LIMIT_MAX       = tostring(var.rate_limit_max_requests)
      ANALYZE_RATE_LIMIT_WINDOW_S  = tostring(var.rate_limit_window_s)
      CHAKRAVYUH_LLM_USAGE_LOG     = "/tmp/api_usage.log"
      GOOGLE_GEMINI_API_KEY        = var.google_gemini_api_key
      AWS_LWA_READINESS_CHECK_PATH = "/healthz"
    })
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.api.name
  }

  depends_on = [aws_iam_role_policy.api]
}

resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.api.function_name
  authorization_type = "NONE"
  # CORS is handled by FastAPI's CORSMiddleware; configuring it here too
  # would send duplicate headers.
}

locals {
  # Function URLs end in "/"; API paths start with "/".
  api_base_url = trimsuffix(aws_lambda_function_url.api.function_url, "/")
}

# Public access to a NONE-auth function URL needs both statements.
resource "aws_lambda_permission" "api_url" {
  statement_id           = "FunctionURLAllowPublicAccess"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.api.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "api_url_invoke" {
  statement_id             = "FunctionURLAllowInvokeAction"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.api.function_name
  principal                = "*"
  invoked_via_function_url = true
}

# --- retrain worker --------------------------------------------------------------

resource "aws_iam_role" "worker" {
  name               = "${local.name}-worker"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# CloudWatch Logs: write this function's log group.
resource "aws_iam_role_policy_attachment" "worker_logs" {
  role       = aws_iam_role.worker.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "worker" {
  source_policy_documents = [data.aws_iam_policy_document.data_api.json]

  statement {
    sid       = "ReadWriteModels"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.models.arn}/models/*"]
  }
  statement {
    sid       = "ListModels"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.models.arn]
  }
  statement {
    sid       = "ConsumeRetrainQueue"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.retrain.arn]
  }
}

resource "aws_iam_role_policy" "worker" {
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker.json
}

resource "aws_lambda_function" "worker" {
  function_name = "${local.name}-retrain-worker"
  role          = aws_iam_role.worker.arn
  package_type  = "Image"
  image_uri     = local.backend_image_uri
  architectures = ["x86_64"]
  memory_size   = var.worker_memory_mb
  timeout       = var.worker_timeout_s

  image_config {
    command = ["uvicorn", "web.worker:app", "--host", "0.0.0.0", "--port", "8000"]
  }

  ephemeral_storage {
    size = 2048
  }


  environment {
    variables = merge(local.common_env, {
      AWS_LWA_READINESS_CHECK_PATH = "/healthz"
      # Lambda Web Adapter: a 5xx from POST /events fails the invocation,
      # so SQS retries the job (and dead-letters it after the last attempt).
      AWS_LWA_ERROR_STATUS_CODES = "500-599"
    })
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.worker.name
  }

  depends_on = [aws_iam_role_policy.worker]
}

resource "aws_lambda_event_source_mapping" "retrain" {
  event_source_arn = aws_sqs_queue.retrain.arn
  function_name    = aws_lambda_function.worker.arn
  batch_size       = 1
}
