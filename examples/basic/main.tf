terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = "eu-west-1"
}

# ── Minimal usage (tag-based ASG discovery, no Slack, no ALB) ────────────────

module "payments_restart" {
  source = "../../modules/asg-restart"

  name        = "payments"
  environment = "prod"

  # ASG discovery: all tags must match exactly one ASG
  asg_tags = {
    Service     = "payments"
    Environment = "prod"
    ManagedBy   = "terraform"
  }

  tags = {
    Team    = "platform"
    CostCentre = "platform-infra"
  }
}

# ── Full usage (explicit ASG, ALB health check, Slack notifications) ─────────

data "aws_lb_target_group" "payments" {
  name = "payments-prod-tg"
}

module "payments_restart_full" {
  source = "../../modules/asg-restart"

  name        = "payments-full"
  environment = "prod"

  # Explicit ASG name (takes precedence over asg_tags)
  asg_name = "payments-prod-asg-20241201"

  # ALB health validation
  target_group_arn = data.aws_lb_target_group.payments.arn

  # Refresh tuning
  min_healthy_percentage       = 100   # Zero downtime: keep all instances healthy
  instance_warmup_seconds      = 180   # 3 min warmup for JVM warmup
  health_check_interval_seconds = 30
  health_check_timeout_minutes  = 45

  # Slack notifications
  slack_webhook_url = var.slack_webhook_url
  slack_channel     = "#payments-deploys"

  # VPC (if Lambdas need to reach internal endpoints)
  lambda_subnet_ids         = ["subnet-abc123", "subnet-def456"]
  lambda_security_group_ids = ["sg-xyz789"]

  tags = {
    Team       = "payments"
    CostCentre = "payments-engineering"
  }
}

# ── Outputs ───────────────────────────────────────────────────────────────────

output "restart_endpoint" {
  value = module.payments_restart.api_endpoint
}

output "restart_api_key" {
  value     = module.payments_restart.api_key_value
  sensitive = true
}

# ── Variable (keep Slack URL out of code) ────────────────────────────────────

variable "slack_webhook_url" {
  type      = string
  sensitive = true
  default   = null
}
