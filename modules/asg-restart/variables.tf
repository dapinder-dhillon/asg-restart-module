variable "name" {
  description = "Unique name for this restart module instance (used in resource naming)"
  type        = string
}

variable "environment" {
  description = "Deployment environment (e.g. prod, staging)"
  type        = string
}

# ── ASG discovery ────────────────────────────────────────────────────────────

variable "asg_name" {
  description = "Explicit ASG name. If set, tag-based discovery is skipped."
  type        = string
  default     = null
}

variable "asg_tags" {
  description = "Tag map used to discover the ASG when asg_name is not set. All tags must match."
  type        = map(string)
  default     = {}
}

# ── Health checking ──────────────────────────────────────────────────────────

variable "target_group_arn" {
  description = "ALB/NLB target group ARN for health validation. Strongly recommended."
  type        = string
  default     = null
}

variable "health_check_interval_seconds" {
  description = "How often (seconds) the workflow polls health during a refresh"
  type        = number
  default     = 30
}

variable "health_check_timeout_minutes" {
  description = "Maximum time (minutes) to wait for a healthy refresh before failing"
  type        = number
  default     = 30
}

variable "min_healthy_percentage" {
  description = "Minimum healthy instance % maintained during instance refresh"
  type        = number
  default     = 90
}

# ── Instance refresh ─────────────────────────────────────────────────────────

variable "instance_warmup_seconds" {
  description = "Warmup time (seconds) given to each new instance before health checks begin"
  type        = number
  default     = 120
}

# ── Notifications ────────────────────────────────────────────────────────────

variable "slack_webhook_url" {
  description = "Slack incoming webhook URL. Leave null to disable Slack notifications."
  type        = string
  default     = null
  sensitive   = true
}

variable "slack_channel" {
  description = "Slack channel to post notifications (e.g. #deploys). Used only if slack_webhook_url is set."
  type        = string
  default     = "#deployments"
}

# ── API ───────────────────────────────────────────────────────────────────────

variable "api_key_required" {
  description = "Require an API key on the /restart endpoint"
  type        = bool
  default     = true
}

variable "allowed_principals" {
  description = "Optional list of IAM principal ARNs allowed to invoke the API Gateway directly"
  type        = list(string)
  default     = []
}

# ── Lambda ────────────────────────────────────────────────────────────────────

variable "lambda_memory_mb" {
  description = "Memory (MB) for all Lambdas in this module"
  type        = number
  default     = 256
}

variable "lambda_timeout_seconds" {
  description = "Timeout (seconds) for all Lambdas in this module"
  type        = number
  default     = 60
}

variable "lambda_subnet_ids" {
  description = "Optional VPC subnet IDs for Lambda. Leave empty for default (no VPC)."
  type        = list(string)
  default     = []
}

variable "lambda_security_group_ids" {
  description = "Optional VPC security group IDs for Lambda."
  type        = list(string)
  default     = []
}

# ── Tagging ───────────────────────────────────────────────────────────────────

variable "tags" {
  description = "Tags applied to all resources created by this module"
  type        = map(string)
  default     = {}
}
