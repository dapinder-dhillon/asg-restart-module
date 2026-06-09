"""
Worker Lambda — executes ASG operations on behalf of the Step Functions workflow.

Dispatches on event["action"]:
  - discover_asg         → find the ASG (by name or tags)
  - start_instance_refresh → call StartInstanceRefresh
  - check_health         → poll refresh status + optional ALB health
"""

import json
import logging
import os
import time
from typing import Optional

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

asg_client = boto3.client("autoscaling")
elb_client = boto3.client("elbv2")

# Configuration from environment
ASG_NAME = os.environ.get("ASG_NAME", "").strip() or None
ASG_TAGS: dict = json.loads(os.environ.get("ASG_TAGS", "{}"))
TARGET_GROUP_ARN = os.environ.get("TARGET_GROUP_ARN", "").strip() or None
MIN_HEALTHY_PERCENTAGE = int(os.environ.get("MIN_HEALTHY_PERCENTAGE", "90"))
INSTANCE_WARMUP_SECONDS = int(os.environ.get("INSTANCE_WARMUP_SECONDS", "120"))
HEALTH_CHECK_TIMEOUT_MINUTES = int(os.environ.get("HEALTH_CHECK_TIMEOUT_MINUTES", "30"))
ENVIRONMENT = os.environ["ENVIRONMENT"]
MODULE_NAME = os.environ["MODULE_NAME"]


# ── Custom errors (raised as Lambda exceptions, caught by SFN Catch blocks) ──

class ASGNotFoundError(Exception):
    pass


class MultipleASGsFoundError(Exception):
    pass


class InstanceRefreshInProgress(Exception):
    pass


# ── Action dispatcher ─────────────────────────────────────────────────────────

def lambda_handler(event, context):
    action = event.get("action")
    execution_id = event.get("execution_id", "unknown")
    logger.info("Worker action=%s execution=%s", action, execution_id)

    if action == "discover_asg":
        return handle_discover_asg(event)
    elif action == "start_instance_refresh":
        return handle_start_refresh(event)
    elif action == "check_health":
        return handle_check_health(event)
    else:
        raise ValueError(f"Unknown action: '{action}'")


# ── discover_asg ──────────────────────────────────────────────────────────────

def handle_discover_asg(event: dict) -> dict:
    """
    Returns: { "asg_name": str, "instance_count": int }
    Raises: ASGNotFoundError | MultipleASGsFoundError
    """
    if ASG_NAME:
        logger.info("Using explicit ASG name: %s", ASG_NAME)
        asg = _get_asg_by_name(ASG_NAME)
        return _asg_summary(asg)

    if ASG_TAGS:
        logger.info("Discovering ASG by tags: %s", ASG_TAGS)
        asgs = _find_asgs_by_tags(ASG_TAGS)

        if not asgs:
            raise ASGNotFoundError(
                f"No ASG found matching tags: {ASG_TAGS} in environment '{ENVIRONMENT}'"
            )
        if len(asgs) > 1:
            names = [a["AutoScalingGroupName"] for a in asgs]
            raise MultipleASGsFoundError(
                f"Expected exactly 1 ASG, found {len(asgs)}: {names}. "
                "Set asg_name explicitly or narrow the asg_tags."
            )

        return _asg_summary(asgs[0])

    raise ASGNotFoundError(
        "Neither asg_name nor asg_tags are configured. "
        "Set at least one in the Terraform module."
    )


def _get_asg_by_name(name: str) -> dict:
    resp = asg_client.describe_auto_scaling_groups(AutoScalingGroupNames=[name])
    groups = resp.get("AutoScalingGroups", [])
    if not groups:
        raise ASGNotFoundError(f"ASG '{name}' not found")
    return groups[0]


def _find_asgs_by_tags(tags: dict) -> list:
    """Fetch all ASGs and filter by exact tag match (all tags must be present)."""
    paginator = asg_client.get_paginator("describe_auto_scaling_groups")
    all_asgs = []
    for page in paginator.paginate():
        all_asgs.extend(page["AutoScalingGroups"])

    def matches(asg: dict) -> bool:
        asg_tag_map = {t["Key"]: t["Value"] for t in asg.get("Tags", [])}
        return all(asg_tag_map.get(k) == v for k, v in tags.items())

    return [a for a in all_asgs if matches(a)]


def _asg_summary(asg: dict) -> dict:
    return {
        "asg_name": asg["AutoScalingGroupName"],
        "instance_count": len(asg.get("Instances", [])),
        "desired_capacity": asg.get("DesiredCapacity", 0),
    }


# ── start_instance_refresh ────────────────────────────────────────────────────

def handle_start_refresh(event: dict) -> dict:
    """
    Returns: { "instance_refresh_id": str, "started_at": int }
    Raises: InstanceRefreshInProgress (retryable)
    """
    asg_name = event["asg_name"]

    try:
        resp = asg_client.start_instance_refresh(
            AutoScalingGroupName=asg_name,
            Strategy="Rolling",
            Preferences={
                "MinHealthyPercentage": MIN_HEALTHY_PERCENTAGE,
                "InstanceWarmup": INSTANCE_WARMUP_SECONDS,
                "SkipMatching": False,
                "AutoRollback": True,
            },
        )
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "InstanceRefreshInProgress":
            raise InstanceRefreshInProgress(
                f"ASG '{asg_name}' already has an instance refresh in progress"
            ) from exc
        raise

    refresh_id = resp["InstanceRefreshId"]
    logger.info("Started instance refresh %s on ASG %s", refresh_id, asg_name)

    return {
        "instance_refresh_id": refresh_id,
        "asg_name": asg_name,
        "started_at": int(time.time()),
    }


# ── check_health ──────────────────────────────────────────────────────────────

def handle_check_health(event: dict) -> dict:
    """
    Returns:
      { "status": "IN_PROGRESS"|"HEALTHY"|"FAILED"|"CANCELLED",
        "percentage_complete": int,
        "instances_refreshed": int,
        "duration_seconds": int }
    """
    asg_name = event["asg_name"]
    refresh_id = event["refresh_id"]
    started_at = event.get("started_at", int(time.time()))

    # 1. Check the instance refresh status
    refresh_status, pct_complete, instances_refreshed = _get_refresh_status(
        asg_name, refresh_id
    )
    duration_seconds = int(time.time()) - started_at

    logger.info(
        "Refresh %s: status=%s pct=%s instances=%s duration=%ss",
        refresh_id, refresh_status, pct_complete, instances_refreshed, duration_seconds,
    )

    # Terminal failure states
    if refresh_status in ("Failed", "Cancelled", "RollbackFailed"):
        return {
            "status": "FAILED",
            "refresh_status": refresh_status,
            "percentage_complete": pct_complete,
            "instances_refreshed": instances_refreshed,
            "duration_seconds": duration_seconds,
        }

    if refresh_status == "Cancelling":
        return {
            "status": "CANCELLED",
            "refresh_status": refresh_status,
            "percentage_complete": pct_complete,
            "instances_refreshed": instances_refreshed,
            "duration_seconds": duration_seconds,
        }

    # Successful completion
    if refresh_status in ("Successful", "RollbackSuccessful"):
        # If target group configured, do a final ALB health sanity check
        if TARGET_GROUP_ARN:
            healthy, total, unhealthy_ids = _check_target_group_health(TARGET_GROUP_ARN)
            logger.info(
                "Target group health: %s/%s healthy, unhealthy=%s",
                healthy, total, unhealthy_ids,
            )
            if unhealthy_ids:
                logger.warning("Refresh complete but unhealthy targets remain: %s", unhealthy_ids)
                # Don't fail — ASG refresh succeeded. Log the discrepancy.

        return {
            "status": "HEALTHY",
            "refresh_status": refresh_status,
            "percentage_complete": 100,
            "instances_refreshed": instances_refreshed,
            "duration_seconds": duration_seconds,
        }

    # Still in progress — Step Functions will loop back via WaitBeforePoll
    return {
        "status": "IN_PROGRESS",
        "refresh_status": refresh_status,
        "percentage_complete": pct_complete,
        "instances_refreshed": instances_refreshed,
        "duration_seconds": duration_seconds,
    }


def _get_refresh_status(asg_name: str, refresh_id: str) -> tuple[str, int, int]:
    """Returns (status, percentage_complete, instances_refreshed)."""
    resp = asg_client.describe_instance_refreshes(
        AutoScalingGroupName=asg_name,
        InstanceRefreshIds=[refresh_id],
    )
    refreshes = resp.get("InstanceRefreshes", [])
    if not refreshes:
        raise ValueError(f"Instance refresh '{refresh_id}' not found on ASG '{asg_name}'")

    r = refreshes[0]
    return (
        r.get("Status", "Unknown"),
        r.get("PercentageComplete", 0),
        r.get("InstancesToUpdate", 0),
    )


def _check_target_group_health(target_group_arn: str) -> tuple[int, int, list]:
    """Returns (healthy_count, total_count, unhealthy_instance_ids)."""
    resp = elb_client.describe_target_health(TargetGroupArn=target_group_arn)
    targets = resp.get("TargetHealthDescriptions", [])

    healthy = [t for t in targets if t["TargetHealth"]["State"] == "healthy"]
    unhealthy = [
        t["Target"]["Id"]
        for t in targets
        if t["TargetHealth"]["State"] not in ("healthy", "draining", "unused")
    ]

    return len(healthy), len(targets), unhealthy
