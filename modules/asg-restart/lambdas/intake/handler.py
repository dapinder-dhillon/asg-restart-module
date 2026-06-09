"""
Intake Lambda — validates the restart request and starts a Step Functions execution.

Input (API Gateway proxy event):
  POST /restart
  {
    "environment": "prod",
    "reason": "manual restart after config change",
    "requested_by": "engineer@example.com"
  }

Response:
  202 Accepted
  {
    "execution_id": "arn:aws:states:...",
    "execution_name": "restart-prod-1234567890",
    "status": "STARTED",
    "status_url": "https://console.aws.amazon.com/states/..."
  }
"""

import json
import logging
import os
import re
import time
import uuid

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sfn = boto3.client("stepfunctions")

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
ENVIRONMENT = os.environ["ENVIRONMENT"]
MODULE_NAME = os.environ["MODULE_NAME"]

# Validation
MAX_REASON_LEN = 500
VALID_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ValidationError(Exception):
    pass


def validate_input(body: dict) -> dict:
    """Validate and normalise the incoming request body."""
    environment = body.get("environment", "").strip()
    if not environment:
        raise ValidationError("'environment' is required")
    if environment != ENVIRONMENT:
        raise ValidationError(
            f"environment '{environment}' does not match this module's environment '{ENVIRONMENT}'"
        )

    reason = body.get("reason", "").strip()
    if not reason:
        raise ValidationError("'reason' is required")
    if len(reason) > MAX_REASON_LEN:
        raise ValidationError(f"'reason' must be <= {MAX_REASON_LEN} characters")

    requested_by = body.get("requested_by", "").strip()
    if not requested_by:
        raise ValidationError("'requested_by' is required")
    if not VALID_EMAIL_RE.match(requested_by):
        raise ValidationError("'requested_by' must be a valid email address")

    return {
        "environment": environment,
        "reason": reason,
        "requested_by": requested_by,
    }


def lambda_handler(event, context):
    logger.info("Intake received: %s", json.dumps(event))

    # Parse body
    try:
        raw_body = event.get("body") or "{}"
        if isinstance(raw_body, str):
            body = json.loads(raw_body)
        else:
            body = raw_body
    except json.JSONDecodeError as exc:
        return _response(400, {"error": "Invalid JSON in request body", "detail": str(exc)})

    # Validate
    try:
        validated = validate_input(body)
    except ValidationError as exc:
        return _response(400, {"error": str(exc)})

    # Build unique execution name (SFN names must be <= 80 chars, alphanumeric + hyphens)
    short_id = str(uuid.uuid4())[:8]
    execution_name = f"{MODULE_NAME}-{ENVIRONMENT}-{int(time.time())}-{short_id}"

    # Start execution
    try:
        result = sfn.start_execution(
            stateMachineArn=STATE_MACHINE_ARN,
            name=execution_name,
            input=json.dumps(validated),
        )
    except sfn.exceptions.ExecutionAlreadyExists:
        return _response(409, {
            "error": "A restart execution with this name already exists",
            "execution_name": execution_name,
        })
    except Exception as exc:
        logger.exception("Failed to start execution")
        return _response(500, {"error": "Failed to start restart workflow", "detail": str(exc)})

    execution_arn = result["executionArn"]
    region = execution_arn.split(":")[3]
    console_url = (
        f"https://{region}.console.aws.amazon.com/states/home"
        f"?region={region}#/executions/details/{execution_arn}"
    )

    logger.info(
        "Started execution: %s for %s/%s",
        execution_name,
        ENVIRONMENT,
        validated["requested_by"],
    )

    return _response(202, {
        "execution_id": execution_arn,
        "execution_name": execution_name,
        "status": "STARTED",
        "status_url": console_url,
        "message": (
            f"Restart workflow started for environment '{ENVIRONMENT}'. "
            f"Track progress at the status_url."
        ),
    })


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
