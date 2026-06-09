# asg-restart Terraform module

A reusable, cloud-native module for **safe, self-service restarts** of services running behind AWS Auto Scaling Groups.

> A restart means **instance replacement + health validation** — not a process restart, not a reboot. Every invocation runs a full `StartInstanceRefresh` and waits for confirmation that the new instances are healthy.

---

## Architecture

```
Client (curl / CLI / Postman / Backstage)
  → API Gateway (POST /restart + API key)
  → Intake Lambda (validate + start execution)
  → Step Functions (orchestrate workflow)
      ├── Notify (Slack, optional)
      ├── Discover ASG (by tag or name)
      ├── StartInstanceRefresh
      ├── Poll health (loop until healthy or timeout)
      └── Notify success/failure (Slack, optional)
  → Worker Lambda (all AWS API calls)
  → ASG + optional ALB target group
```

---

## Usage

### Minimal (tag-based discovery)

```hcl
module "payments_restart" {
  source = "github.com/your-org/terraform-modules//asg-restart"

  name        = "payments"
  environment = "prod"

  asg_tags = {
    Service     = "payments"
    Environment = "prod"
  }
}

output "endpoint" {
  value = module.payments_restart.api_endpoint
}
```

### Full configuration

```hcl
module "payments_restart" {
  source = "github.com/your-org/terraform-modules//asg-restart"

  name        = "payments"
  environment = "prod"

  # ASG — explicit name OR tags (not both required; name takes precedence)
  asg_name = "payments-prod-asg"

  # Health validation via ALB target group
  target_group_arn = aws_lb_target_group.payments.arn

  # Tuning
  min_healthy_percentage        = 100   # zero-downtime rolling replace
  instance_warmup_seconds       = 180
  health_check_interval_seconds = 30
  health_check_timeout_minutes  = 45

  # Slack (omit to disable)
  slack_webhook_url = var.slack_webhook_url
  slack_channel     = "#payments-deploys"

  # VPC
  lambda_subnet_ids         = module.vpc.private_subnet_ids
  lambda_security_group_ids = [aws_security_group.lambda.id]

  tags = {
    Team = "payments"
  }
}
```

---

## Triggering a restart

```bash
# Get the endpoint and key from Terraform outputs
ENDPOINT=$(terraform output -raw restart_endpoint)
API_KEY=$(terraform output -raw restart_api_key)

curl -X POST "$ENDPOINT" \
  -H "x-api-key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "environment": "prod",
    "reason": "post-deploy config flush",
    "requested_by": "engineer@example.com"
  }'
```

Response (202 Accepted):

```json
{
  "execution_id": "arn:aws:states:eu-west-1:123456789:execution:payments-prod-restart:...",
  "execution_name": "payments-prod-1712345678-a1b2c3d4",
  "status": "STARTED",
  "status_url": "https://eu-west-1.console.aws.amazon.com/states/...",
  "message": "Restart workflow started for environment 'prod'. Track progress at the status_url."
}
```

---

## Inputs

| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| `name` | string | yes | — | Unique name for this module instance |
| `environment` | string | yes | — | Deployment environment |
| `asg_name` | string | no | `null` | Explicit ASG name (overrides tag discovery) |
| `asg_tags` | map(string) | no | `{}` | Tags to discover the ASG |
| `target_group_arn` | string | no | `null` | ALB/NLB target group for health validation |
| `min_healthy_percentage` | number | no | `90` | Min healthy % during rolling refresh |
| `instance_warmup_seconds` | number | no | `120` | Warmup time per new instance |
| `health_check_interval_seconds` | number | no | `30` | Poll interval during refresh |
| `health_check_timeout_minutes` | number | no | `30` | Max wait time before declaring failure |
| `slack_webhook_url` | string | no | `null` | Slack webhook (omit to disable notifications) |
| `slack_channel` | string | no | `#deployments` | Slack channel |
| `api_key_required` | bool | no | `true` | Require API key on endpoint |
| `lambda_subnet_ids` | list(string) | no | `[]` | VPC subnets for Lambdas |
| `lambda_security_group_ids` | list(string) | no | `[]` | VPC security groups for Lambdas |
| `tags` | map(string) | no | `{}` | Tags applied to all resources |

## Outputs

| Name | Description |
|------|-------------|
| `api_endpoint` | POST endpoint URL |
| `api_key_value` | API key (sensitive) |
| `state_machine_arn` | Step Functions ARN |
| `log_group_sfn` | CloudWatch log group for executions |

---

## Design decisions

**Why Step Functions?** A restart is a long-running, stateful workflow with retries, waits, and branching. Lambda alone is synchronous and stateless. Step Functions provides durable state, visual execution tracking, built-in retry logic, and a timeout that survives Lambda invocations.

**Why `StartInstanceRefresh` and not Terraform apply?** Terraform is for desired-state management, not runtime operations. Calling `apply` to trigger a restart risks unintended changes from drift and is slow. `StartInstanceRefresh` is the AWS-native API designed exactly for this use case — rolling instance replacement with configurable health thresholds.

**Why tag-based ASG discovery?** ASG names change across deployments (e.g. when a launch template is replaced). Tags are stable. The module accepts either, but tag-based discovery is the safer default.

**Why is the notifier a separate Lambda?** Separation of concerns. The worker should never fail due to a Slack outage, and the notifier has no AWS permissions it doesn't need. Step Functions handles retries on notification failure independently of the restart workflow.

---

## Security

- API Gateway endpoint is protected by API key by default (`api_key_required = true`)
- All IAM roles are least-privilege — each Lambda only has the permissions it needs
- Slack webhook URL is marked `sensitive = true` and is never logged
- Intake Lambda validates the `environment` field against its own `ENVIRONMENT` env var — cross-environment calls are rejected at the API layer

---

## Observability

- All Lambdas log to CloudWatch with 30-day retention
- Step Functions logs every state transition to `/aws/states/{prefix}-restart`
- The `status_url` in the API response links directly to the execution in the AWS console
- Slack notifications include execution ID, duration, and instance count

---

## Requirements

- Terraform >= 1.5
- AWS provider ~> 5.0
- Python 3.12 (Lambda runtime — managed by AWS)

---

## Module file structure

```
modules/asg-restart/
├── main.tf                         # Lambda, API Gateway, Step Functions
├── iam.tf                          # IAM roles and policies
├── variables.tf                    # All input variables
├── outputs.tf                      # Exposed values
├── step_functions/
│   └── restart_workflow.asl.json   # State machine definition
└── lambdas/
    ├── intake/
    │   └── handler.py              # Validate + start SFN execution
    ├── worker/
    │   └── handler.py              # ASG discover, refresh, health check
    └── notifier/
        └── handler.py              # Slack notifications (optional)

examples/
└── basic/
    └── main.tf                     # Minimal + full usage examples
```
