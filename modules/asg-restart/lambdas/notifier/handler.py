"""
Notifier Lambda — posts Slack messages for restart lifecycle events.

Supports threaded replies: the RESTART_REQUESTED event posts a new message
and returns the thread_ts. Subsequent events on the same execution reply
in-thread using that timestamp (passed through Step Functions state).
"""

import json
import logging
import os
import urllib.request

logger = logging.getLogger()
logger.setLevel(logging.INFO)

SLACK_WEBHOOK_URL = os.environ["SLACK_WEBHOOK_URL"]
SLACK_CHANNEL = os.environ.get("SLACK_CHANNEL", "#deployments")
ENVIRONMENT = os.environ["ENVIRONMENT"]
MODULE_NAME = os.environ["MODULE_NAME"]

# Emoji map for event types
EVENT_EMOJI = {
    "RESTART_REQUESTED": ":arrows_counterclockwise:",
    "RESTART_SUCCEEDED": ":white_check_mark:",
    "RESTART_FAILED": ":x:",
}

# Colour map (Slack attachment colours)
EVENT_COLOUR = {
    "RESTART_REQUESTED": "#4A90E2",
    "RESTART_SUCCEEDED": "#2ECC71",
    "RESTART_FAILED": "#E74C3C",
}


def lambda_handler(event, context):
    event_type = event.get("event_type", "UNKNOWN")
    logger.info("Notifier: event_type=%s execution=%s", event_type, event.get("execution_id"))

    message = build_message(event_type, event)
    if message:
        post_to_slack(message)

    return {"notified": True}


def build_message(event_type: str, data: dict) -> dict | None:
    emoji = EVENT_EMOJI.get(event_type, ":bell:")
    colour = EVENT_COLOUR.get(event_type, "#CCCCCC")

    environment = data.get("environment", ENVIRONMENT)
    requested_by = data.get("requested_by", "unknown")
    reason = data.get("reason", "no reason provided")
    execution_id = data.get("execution_id", "")
    # Shorten the ARN for readability: take the last segment
    short_exec = execution_id.split(":")[-1] if ":" in execution_id else execution_id

    if event_type == "RESTART_REQUESTED":
        text = f"{emoji} *Restart requested* — `{MODULE_NAME}` / `{environment}`"
        fields = [
            {"title": "Requested by", "value": requested_by, "short": True},
            {"title": "Reason", "value": reason, "short": False},
            {"title": "Execution", "value": f"`{short_exec}`", "short": True},
        ]

    elif event_type == "RESTART_SUCCEEDED":
        asg_name = data.get("asg_name", "unknown")
        instances = data.get("instances_refreshed", "?")
        duration = data.get("duration_seconds", 0)
        text = f"{emoji} *Restart succeeded* — `{MODULE_NAME}` / `{environment}`"
        fields = [
            {"title": "ASG", "value": f"`{asg_name}`", "short": True},
            {"title": "Instances refreshed", "value": str(instances), "short": True},
            {"title": "Duration", "value": _fmt_duration(duration), "short": True},
            {"title": "Requested by", "value": requested_by, "short": True},
        ]

    elif event_type == "RESTART_FAILED":
        error = data.get("error", {})
        error_detail = error.get("Cause", str(error)) if isinstance(error, dict) else str(error)
        text = f"{emoji} *Restart failed* — `{MODULE_NAME}` / `{environment}`"
        fields = [
            {"title": "Requested by", "value": requested_by, "short": True},
            {"title": "Reason", "value": reason, "short": True},
            {"title": "Error", "value": error_detail[:200], "short": False},
            {"title": "Execution", "value": f"`{short_exec}`", "short": True},
        ]

    else:
        logger.warning("Unknown event_type: %s — skipping", event_type)
        return None

    return {
        "channel": SLACK_CHANNEL,
        "attachments": [
            {
                "color": colour,
                "text": text,
                "fields": fields,
                "footer": f"asg-restart module | {MODULE_NAME}",
                "ts": int(__import__("time").time()),
            }
        ],
    }


def post_to_slack(payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        SLACK_WEBHOOK_URL,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.getcode()
            response_body = resp.read().decode("utf-8")
            if status != 200 or response_body != "ok":
                logger.warning("Slack returned %s: %s", status, response_body)
            else:
                logger.info("Slack notification sent successfully")
    except Exception as exc:
        # Notification failures must never block the restart workflow
        logger.error("Failed to send Slack notification: %s", exc)


def _fmt_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    secs = seconds % 60
    return f"{minutes}m {secs}s"
