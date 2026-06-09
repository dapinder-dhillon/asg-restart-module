output "api_endpoint" {
  description = "REST API endpoint for triggering a restart"
  value       = "${aws_api_gateway_stage.this.invoke_url}/restart"
}

output "api_key_value" {
  description = "API key value (if api_key_required = true). Store this securely."
  value       = var.api_key_required ? aws_api_gateway_api_key.this[0].value : null
  sensitive   = true
}

output "state_machine_arn" {
  description = "Step Functions state machine ARN"
  value       = aws_sfn_state_machine.restart.arn
}

output "state_machine_name" {
  description = "Step Functions state machine name"
  value       = aws_sfn_state_machine.restart.name
}

output "intake_lambda_arn" {
  description = "Intake Lambda ARN"
  value       = aws_lambda_function.intake.arn
}

output "worker_lambda_arn" {
  description = "Worker Lambda ARN"
  value       = aws_lambda_function.worker.arn
}

output "log_group_sfn" {
  description = "CloudWatch log group for Step Functions executions"
  value       = aws_cloudwatch_log_group.sfn.name
}
