variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "chakravyuh"
}

variable "region" {
  description = "AWS region."
  type        = string
  default     = "ap-south-1"
}

# --- secrets (set in terraform.tfvars, never commit it) ---------------------

variable "upstash_redis_rest_url" {
  description = "Upstash Redis REST URL used for API rate limiting."
  type        = string
}

variable "upstash_redis_rest_token" {
  description = "Upstash Redis REST token."
  type        = string
  sensitive   = true
}

variable "google_gemini_api_key" {
  description = "Optional Gemini key for AI analyst notes. Empty = template fallback."
  type        = string
  default     = ""
  sensitive   = true
}

# --- sizing ------------------------------------------------------------------

variable "api_memory_mb" {
  description = "API Lambda memory (CPU scales with it)."
  type        = number
  default     = 3008
}

variable "worker_memory_mb" {
  description = "Retrain worker Lambda memory."
  type        = number
  default     = 3008
}

variable "worker_timeout_s" {
  description = "Retrain worker timeout (Lambda maximum is 900)."
  type        = number
  default     = 900
}

variable "retrain_max_attempts" {
  description = "Deliveries of a retrain job before it moves to the dead-letter queue."
  type        = number
  default     = 3
}

variable "db_max_acu" {
  description = "Aurora Serverless v2 maximum capacity (ACUs)."
  type        = number
  default     = 1
}

variable "db_auto_pause_seconds" {
  description = "Idle seconds before Aurora pauses to 0 ACU (300 is the minimum)."
  type        = number
  default     = 300
}

variable "rate_limit_max_requests" {
  description = "Max /api/analyze requests per client IP per window."
  type        = number
  default     = 30
}

variable "rate_limit_window_s" {
  type    = number
  default = 60
}

# --- monitoring ----------------------------------------------------------------

variable "alarm_email" {
  description = "Email subscribed to CloudWatch alarm notifications. Empty = no subscription."
  type        = string
  default     = ""
}

variable "log_retention_days" {
  type    = number
  default = 30
}

# --- safety ------------------------------------------------------------------

variable "protect_data" {
  description = "Deletion protection on the database and model bucket. Set false before `terraform destroy`."
  type        = bool
  default     = true
}
