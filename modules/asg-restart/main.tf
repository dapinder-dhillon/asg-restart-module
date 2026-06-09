locals {
  prefix = "${var.name}-${var.environment}"

  # Merge caller-supplied tags with module-level tracking tags
  common_tags = merge(var.tags, {
    ManagedBy   = "terraform"
    Module      = "asg-restart"
    Environment = var.environment
  })

  # Feature flags derived from inputs
  notifications_enabled = var.slack_webhook_url != null
  vpc_enabled           = length(var.lambda_subnet_ids) > 0
}

# ── Lambda packaging ──────────────────────────────────────────────────────────

data "archive_file" "intake" {
  type        = "zip"
  source_dir  = "${path.module}/lambdas/intake"
  output_path = "${path.root}/.terraform/tmp/${local.prefix}-intake.zip"
}

data "archive_file" "worker" {
  type        = "zip"
  source_dir  = "${path.module}/lambdas/worker"
  output_path = "${path.root}/.terraform/tmp/${local.prefix}-worker.zip"
}

data "archive_file" "notifier" {
  count       = local.notifications_enabled ? 1 : 0
  type        = "zip"
  source_dir  = "${path.module}/lambdas/notifier"
  output_path = "${path.root}/.terraform/tmp/${local.prefix}-notifier.zip"
}

# ── CloudWatch log groups ─────────────────────────────────────────────────────

resource "aws_cloudwatch_log_group" "intake" {
  name              = "/aws/lambda/${local.prefix}-intake"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/aws/lambda/${local.prefix}-worker"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "notifier" {
  count             = local.notifications_enabled ? 1 : 0
  name              = "/aws/lambda/${local.prefix}-notifier"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/states/${local.prefix}-restart"
  retention_in_days = 30
  tags              = local.common_tags
}

# ── VPC config (conditional) ──────────────────────────────────────────────────

locals {
  vpc_config = local.vpc_enabled ? [{
    subnet_ids         = var.lambda_subnet_ids
    security_group_ids = var.lambda_security_group_ids
  }] : []
}

# ── Lambda: Intake ────────────────────────────────────────────────────────────

resource "aws_lambda_function" "intake" {
  function_name    = "${local.prefix}-intake"
  role             = aws_iam_role.intake.arn
  filename         = data.archive_file.intake.output_path
  source_code_hash = data.archive_file.intake.output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  memory_size      = var.lambda_memory_mb
  timeout          = var.lambda_timeout_seconds

  environment {
    variables = {
      STATE_MACHINE_ARN = aws_sfn_state_machine.restart.arn
      ENVIRONMENT       = var.environment
      MODULE_NAME       = var.name
    }
  }

  dynamic "vpc_config" {
    for_each = local.vpc_config
    content {
      subnet_ids         = vpc_config.value.subnet_ids
      security_group_ids = vpc_config.value.security_group_ids
    }
  }

  depends_on = [aws_cloudwatch_log_group.intake]
  tags       = local.common_tags
}

# ── Lambda: Worker ────────────────────────────────────────────────────────────

resource "aws_lambda_function" "worker" {
  function_name    = "${local.prefix}-worker"
  role             = aws_iam_role.worker.arn
  filename         = data.archive_file.worker.output_path
  source_code_hash = data.archive_file.worker.output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  memory_size      = var.lambda_memory_mb
  timeout          = var.lambda_timeout_seconds

  environment {
    variables = {
      ASG_NAME                     = var.asg_name != null ? var.asg_name : ""
      ASG_TAGS                     = jsonencode(var.asg_tags)
      TARGET_GROUP_ARN             = var.target_group_arn != null ? var.target_group_arn : ""
      MIN_HEALTHY_PERCENTAGE       = tostring(var.min_healthy_percentage)
      INSTANCE_WARMUP_SECONDS      = tostring(var.instance_warmup_seconds)
      HEALTH_CHECK_TIMEOUT_MINUTES = tostring(var.health_check_timeout_minutes)
      ENVIRONMENT                  = var.environment
      MODULE_NAME                  = var.name
    }
  }

  dynamic "vpc_config" {
    for_each = local.vpc_config
    content {
      subnet_ids         = vpc_config.value.subnet_ids
      security_group_ids = vpc_config.value.security_group_ids
    }
  }

  depends_on = [aws_cloudwatch_log_group.worker]
  tags       = local.common_tags
}

# ── Lambda: Notifier (optional) ───────────────────────────────────────────────

resource "aws_lambda_function" "notifier" {
  count = local.notifications_enabled ? 1 : 0

  function_name    = "${local.prefix}-notifier"
  role             = aws_iam_role.notifier[0].arn
  filename         = data.archive_file.notifier[0].output_path
  source_code_hash = data.archive_file.notifier[0].output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  memory_size      = var.lambda_memory_mb
  timeout          = 30

  environment {
    variables = {
      SLACK_WEBHOOK_URL = var.slack_webhook_url
      SLACK_CHANNEL     = var.slack_channel
      ENVIRONMENT       = var.environment
      MODULE_NAME       = var.name
    }
  }

  dynamic "vpc_config" {
    for_each = local.vpc_config
    content {
      subnet_ids         = vpc_config.value.subnet_ids
      security_group_ids = vpc_config.value.security_group_ids
    }
  }

  depends_on = [aws_cloudwatch_log_group.notifier]
  tags       = local.common_tags
}

# ── Step Functions state machine ──────────────────────────────────────────────

resource "aws_sfn_state_machine" "restart" {
  name     = "${local.prefix}-restart"
  role_arn = aws_iam_role.sfn.arn

  definition = templatefile("${path.module}/step_functions/restart_workflow.asl.json", {
    worker_lambda_arn   = aws_lambda_function.worker.arn
    notifier_lambda_arn = local.notifications_enabled ? aws_lambda_function.notifier[0].arn : ""
    notifications       = local.notifications_enabled
    poll_interval       = var.health_check_interval_seconds
    timeout_seconds     = var.health_check_timeout_minutes * 60
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = true
    level                  = "ALL"
  }

  tags = local.common_tags
}

# ── API Gateway ───────────────────────────────────────────────────────────────

resource "aws_api_gateway_rest_api" "this" {
  name        = "${local.prefix}-restart-api"
  description = "Self-service ASG restart API for ${var.name} (${var.environment})"

  endpoint_configuration {
    types = ["REGIONAL"]
  }

  tags = local.common_tags
}

resource "aws_api_gateway_resource" "restart" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "restart"
}

resource "aws_api_gateway_method" "restart_post" {
  rest_api_id      = aws_api_gateway_rest_api.this.id
  resource_id      = aws_api_gateway_resource.restart.id
  http_method      = "POST"
  authorization    = "NONE"
  api_key_required = var.api_key_required
}

resource "aws_api_gateway_integration" "restart" {
  rest_api_id             = aws_api_gateway_rest_api.this.id
  resource_id             = aws_api_gateway_resource.restart.id
  http_method             = aws_api_gateway_method.restart_post.http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.intake.invoke_arn
}

resource "aws_api_gateway_deployment" "this" {
  rest_api_id = aws_api_gateway_rest_api.this.id

  triggers = {
    redeployment = sha1(jsonencode([
      aws_api_gateway_resource.restart,
      aws_api_gateway_method.restart_post,
      aws_api_gateway_integration.restart,
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_stage" "this" {
  deployment_id = aws_api_gateway_deployment.this.id
  rest_api_id   = aws_api_gateway_rest_api.this.id
  stage_name    = var.environment

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.apigw.arn
    format = jsonencode({
      requestId      = "$context.requestId"
      ip             = "$context.identity.sourceIp"
      requestTime    = "$context.requestTime"
      httpMethod     = "$context.httpMethod"
      resourcePath   = "$context.resourcePath"
      status         = "$context.status"
      responseLength = "$context.responseLength"
    })
  }

  tags = local.common_tags
}

resource "aws_cloudwatch_log_group" "apigw" {
  name              = "/aws/apigateway/${local.prefix}-restart"
  retention_in_days = 30
  tags              = local.common_tags
}

# ── API key (conditional) ─────────────────────────────────────────────────────

resource "aws_api_gateway_api_key" "this" {
  count   = var.api_key_required ? 1 : 0
  name    = "${local.prefix}-restart-key"
  enabled = true
  tags    = local.common_tags
}

resource "aws_api_gateway_usage_plan" "this" {
  count = var.api_key_required ? 1 : 0
  name  = "${local.prefix}-restart-usage-plan"

  api_stages {
    api_id = aws_api_gateway_rest_api.this.id
    stage  = aws_api_gateway_stage.this.stage_name
  }

  throttle_settings {
    burst_limit = 10
    rate_limit  = 5
  }

  tags = local.common_tags
}

resource "aws_api_gateway_usage_plan_key" "this" {
  count         = var.api_key_required ? 1 : 0
  key_id        = aws_api_gateway_api_key.this[0].id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.this[0].id
}

# ── Lambda permission: API Gateway → Intake ───────────────────────────────────

resource "aws_lambda_permission" "apigw_intake" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.intake.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.this.execution_arn}/*/*"
}
