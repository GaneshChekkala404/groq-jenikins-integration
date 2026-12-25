"""Combined Slack bot: AI incident approvals plus Jenkins slash commands.

Required environment files (loaded without overriding already-exported variables):
  secrets/slack.env: SLACK_BOT_TOKEN, SLACK_APP_TOKEN, SLACK_SIGNING_SECRET
  secrets/jenkins.env: JENKINS_URL, JENKINS_USER, JENKINS_API_TOKEN

Optional:
  JENKINS_JOB_NAME (default: groq-jenikins-integration)
  SLACK_ALLOWED_USER_IDS (comma-separated Slack member IDs; required)
  JENKINS_CONSOLE_LOG_LIMIT (default: 3000)
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

BASE_DIR = Path(__file__).resolve().parent
INCIDENT_API = os.getenv("INCIDENT_API", "http://127.0.0.1:8090")
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID", "C0CV0F3NNMV")
JENKINS_JOB_NAME = os.getenv("JENKINS_JOB_NAME", "groq-jenkins-integration").strip()
# Correct the legacy typo used by the first HomeDroid deployment.
if JENKINS_JOB_NAME == "groq-jenikins-integration":
    JENKINS_JOB_NAME = "groq-jenkins-integration"
CONSOLE_LOG_LIMIT = int(os.getenv("JENKINS_CONSOLE_LOG_LIMIT", "3000"))
HTTP_TIMEOUT = float(os.getenv("JENKINS_HTTP_TIMEOUT", "15"))

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
LOG = logging.getLogger("jenkins-ai-slack")


def load_env(path: Path) -> None:
    """Load KEY=VALUE lines, but never overwrite process environment."""
    if not path.exists():
        LOG.info("Environment file not found (may be injected externally): %s", path)
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(BASE_DIR / "secrets" / "slack.env")
load_env(BASE_DIR / "secrets" / "jenkins.env")

SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_APP_TOKEN = os.environ["SLACK_APP_TOKEN"]
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
JENKINS_URL = os.getenv("JENKINS_URL", "http://localhost:8080").rstrip("/")
JENKINS_USER = os.environ["JENKINS_USER"]
JENKINS_API_TOKEN = os.getenv("JENKINS_API_TOKEN") or os.environ["JENKINS_TOKEN"]

parsed_jenkins_url = urlparse(JENKINS_URL)
if parsed_jenkins_url.scheme not in {"http", "https"} or not parsed_jenkins_url.netloc:
    raise RuntimeError("JENKINS_URL must be an absolute HTTP(S) URL")

# Temporary bootstrap allowlist. Move this value to secrets/slack.env after
# the first deployment, then remove this default from source control.
ALLOWED_USER_IDS = {
    item.strip()
    for item in os.getenv("SLACK_ALLOWED_USER_IDS", "U0CV9KS5B0T").split(",")
    if item.strip()
}
if not ALLOWED_USER_IDS:
    raise RuntimeError(
        "Set SLACK_ALLOWED_USER_IDS in secrets/slack.env to the Slack member IDs "
        "permitted to run Jenkins slash commands."
    )

FEATURE_JOB_NAME = os.getenv(
    "JENKINS_FEATURE_JOB_NAME", "ai-failure-analysis-remediation"
).strip()


def build_job_path(job_name: str) -> str:
    """Build a safely encoded Jenkins folder/job path from fixed configuration."""
    path = "/".join(
        f"job/{quote(part, safe='')}" for part in job_name.split("/") if part
    )
    if not path:
        raise RuntimeError("Jenkins job name cannot be empty")
    return path


JOB_PATH = build_job_path(JENKINS_JOB_NAME)
FEATURE_JOB_PATH = build_job_path(FEATURE_JOB_NAME)

app = App(token=SLACK_BOT_TOKEN, signing_secret=SLACK_SIGNING_SECRET)


class JenkinsAPIError(RuntimeError):
    """Safe-to-display Jenkins API error."""


def jenkins_request(method: str, path: str, **kwargs) -> httpx.Response:
    url = f"{JENKINS_URL}/{path.lstrip('/')}"
    try:
        response = httpx.request(
            method,
            url,
            auth=(JENKINS_USER, JENKINS_API_TOKEN),
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
            **kwargs,
        )
    except httpx.HTTPError as exc:
        raise JenkinsAPIError(
            f"Could not reach Jenkins ({exc.__class__.__name__}). Check the private network."
        ) from exc

    if response.status_code in (401, 403):
        raise JenkinsAPIError(
            "Jenkins denied the request. Check the service account, API token, "
            "job permissions, and CSRF crumb requirements."
        )
    if response.status_code == 404:
        raise JenkinsAPIError(
            f"Jenkins job/build was not found. Verify JENKINS_JOB_NAME='{JENKINS_JOB_NAME}'."
        )
    if response.status_code >= 400:
        # Keep a short response excerpt to help diagnose Jenkins API errors.
        detail = " ".join(response.text.split())[:300]
        suffix = f" Response: {detail}" if detail else ""
        raise JenkinsAPIError(f"Jenkins returned HTTP {response.status_code}.{suffix}")
    return response


def slack_user_allowed(user_id: str, respond) -> bool:
    if user_id in ALLOWED_USER_IDS:
        return True
    respond(
        response_type="ephemeral",
        text="You are not authorized to run Jenkins commands.",
    )
    LOG.warning("Blocked Jenkins slash command from Slack user %s", user_id)
    return False


def get_latest_build(job_path: str = JOB_PATH) -> dict:
    response = jenkins_request(
        "GET",
        f"{job_path}/lastBuild/api/json",
        params={"tree": "number,result,building,url,timestamp,duration"},
    )
    try:
        return response.json()
    except ValueError as exc:
        raise JenkinsAPIError("Jenkins returned invalid build metadata.") from exc


# ---------------------------------------------------------------------------
# Existing AI incident notification and human approval workflow
# ---------------------------------------------------------------------------

def post_incident(incident: dict) -> None:
    incident_id = incident["incident_id"]
    app.client.chat_postMessage(
        channel=SLACK_CHANNEL_ID,
        text=f"Jenkins incident: {incident['job']} #{incident['build_number']}",
        blocks=[
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"🚨 Jenkins incident: {incident['job']}"},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Build*\n#{incident['build_number']}"},
                    {"type": "mrkdwn", "text": f"*Result*\n{incident['result']}"},
                    {"type": "mrkdwn", "text": "*Status*\nPENDING"},
                ],
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Root cause*\n{incident['root_cause'][:2500]}"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Recommendation*\n{incident['recommendation'][:1500]}",
                },
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "style": "primary",
                        "action_id": "approve_incident",
                        "value": incident_id,
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Approve remediation?"},
                            "text": {"type": "mrkdwn", "text": "Approve this proposed action?"},
                            "confirm": {"type": "plain_text", "text": "Approve"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "style": "danger",
                        "action_id": "reject_incident",
                        "value": incident_id,
                    },
                ],
            },
        ],
    )


def handle_decision(ack, body, client, decision: str) -> None:
    ack()
    user_id = body.get("user", {}).get("id", "")
    channel_id = body.get("channel", {}).get("id", "")
    message_ts = body.get("message", {}).get("ts", "")
    actions = body.get("actions") or []
    incident_id = actions[0].get("value", "") if actions else ""
    LOG.info(
        "Received incident decision action: decision=%s user_id=%s channel_id=%s "
        "incident_id=%s action_count=%d",
        decision, user_id or "<missing>", channel_id or "<missing>",
        incident_id or "<missing>", len(actions),
    )

    if not incident_id:
        LOG.error("Incident decision action payload did not contain an incident ID")
        return

    if user_id not in ALLOWED_USER_IDS:
        LOG.warning("Blocked incident decision from Slack user %s", user_id)
        if user_id and channel_id:
            client.chat_postEphemeral(
                channel=channel_id,
                user=user_id,
                text="You are not authorized to approve or reject Jenkins remediation.",
            )
        return

    endpoint = "approve" if decision == "APPROVED" else "reject"
    LOG.info(
        "Authorized incident decision; sending request to incident service: "
        "incident_id=%s endpoint=%s",
        incident_id, endpoint,
    )

    try:
        response = httpx.post(
            f"{INCIDENT_API}/incidents/{incident_id}/{endpoint}",
            json={"slack_user_id": user_id},
            timeout=20,
        )
        LOG.info(
            "Incident service decision response: incident_id=%s http_status=%d",
            incident_id, response.status_code,
        )
        if response.status_code == 200:
            result = response.json()
            status = result.get("status", decision)
            message = f"Incident {incident_id}: *{status}*"
            queue_url = result.get("queue_url")
            if queue_url:
                message += f"\nRetry queued: <{queue_url}|Open Jenkins queue>"
            client.chat_update(
                channel=channel_id,
                ts=message_ts,
                text=message,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": message}}],
            )
        elif response.status_code == 409:
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=message_ts,
                text="Decision rejected: this incident is expired or no longer PENDING.",
            )
        elif response.status_code == 404:
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=message_ts,
                text="Incident not found in the incident service.",
            )
        else:
            response.raise_for_status()
    except httpx.HTTPError:
        LOG.exception("Incident decision request failed")
        client.chat_postMessage(
            channel=channel_id,
            thread_ts=message_ts,
            text="The incident service could not confirm the decision. Check the incident audit record.",
        )

@app.action("approve_incident")
def handle_approve(ack, body, client):
    handle_decision(ack, body, client, "APPROVED")


@app.action("reject_incident")
def handle_reject(ack, body, client):
    handle_decision(ack, body, client, "REJECTED")


@app.event("app_mention")
def handle_mention(event, say):
    say("Jenkins AI Incident Monitoring is online.")


# ---------------------------------------------------------------------------
# Jenkins slash commands. These are independent of Groq/AI analysis.
# --------------------------------------------------------------------------------------

@app.command("/build")
def build_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        response = jenkins_request("POST", f"{JOB_PATH}/buildWithParameters")
        queue_location = response.headers.get("Location", "")
        if queue_location:
            queue = urlparse(queue_location)
            if queue.netloc and queue.netloc != parsed_jenkins_url.netloc:
                raise JenkinsAPIError("Jenkins returned an unexpected queue URL.")
            queue_reference = queue.path
        else:
            queue_reference = "Jenkins accepted the request; queue URL was not returned."
        respond(
            response_type="ephemeral",
            text=f"Build queued for *{JENKINS_JOB_NAME}*.\n{queue_reference}",
        )
    except JenkinsAPIError as exc:
        logger.exception("Slack /build failed")
        respond(response_type="ephemeral", text=f"Build trigger failed: {exc}")


@app.command("/build-status")
def build_status_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        build = get_latest_build()
        number = build.get("number", "unknown")
        result = build.get("result") or ("RUNNING" if build.get("building") else "UNKNOWN")
        build_url = build.get("url", "")
        message = f"Latest *{JENKINS_JOB_NAME}* build: *#{number}* | *{result}*"
        if build_url:
            message += f"\n<{build_url}|Open build in Jenkins>"
        respond(response_type="ephemeral", text=message)
    except JenkinsAPIError as exc:
        logger.exception("Slack /build-status failed")
        respond(response_type="ephemeral", text=f"Could not fetch build status: {exc}")


@app.command("/build-log")
def build_log_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        build = get_latest_build()
        number = build.get("number")
        if number is None:
            raise JenkinsAPIError("Jenkins did not return a latest build number.")
        response = jenkins_request("GET", f"{JOB_PATH}/{number}/consoleText")
        output = response.text or "(Console output is empty.)"
        output = output[-CONSOLE_LOG_LIMIT:]
        output = output.replace("```", "` ` `")
        message = (
            f"Console output for *{JENKINS_JOB_NAME}* build *#{number}* "
            f"(last {len(output)} characters):\n```{output}```"
        )
        respond(response_type="ephemeral", text=message)
    except JenkinsAPIError as exc:
        logger.exception("Slack /build-log failed")
        respond(response_type="ephemeral", text=f"Could not fetch build log: {exc}")


# ---------------------------------------------------------------------------
# Feature-branch Jenkins job commands. This job is configured separately in
# Jenkins to check out feature/ai-failure-analysis-remediation.
# ---------------------------------------------------------------------------

@app.command("/build-feature")
def build_feature_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        response = jenkins_request("POST", f"{FEATURE_JOB_PATH}/buildWithParameters")
        queue_location = response.headers.get("Location", "")
        if queue_location:
            queue = urlparse(queue_location)
            if queue.netloc and queue.netloc != parsed_jenkins_url.netloc:
                raise JenkinsAPIError("Jenkins returned an unexpected queue URL.")
            queue_reference = queue.path
        else:
            queue_reference = "Jenkins accepted the request; queue URL was not returned."
        respond(
            response_type="ephemeral",
            text=f"Feature build queued for *{FEATURE_JOB_NAME}* "
                 f"(branch: feature/ai-failure-analysis-remediation).\n{queue_reference}",
        )
    except JenkinsAPIError as exc:
        logger.exception("Slack /build-feature failed")
        respond(response_type="ephemeral", text=f"Feature build trigger failed: {exc}")


@app.command("/build-feature-status")
def build_feature_status_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        build = get_latest_build(FEATURE_JOB_PATH)
        number = build.get("number", "unknown")
        result = build.get("result") or ("RUNNING" if build.get("building") else "UNKNOWN")
        build_url = build.get("url", "")
        message = f"Latest *{FEATURE_JOB_NAME}* build: *#{number}* | *{result}*"
        if build_url:
            message += f"\n<{build_url}|Open feature build in Jenkins>"
        respond(response_type="ephemeral", text=message)
    except JenkinsAPIError as exc:
        logger.exception("Slack /build-feature-status failed")
        respond(response_type="ephemeral", text=f"Could not fetch feature build status: {exc}")


@app.command("/build-feature-log")
def build_feature_log_command(ack, body, respond, logger):
    ack()
    if not slack_user_allowed(body.get("user_id", ""), respond):
        return
    try:
        build = get_latest_build(FEATURE_JOB_PATH)
        number = build.get("number")
        if number is None:
            raise JenkinsAPIError("Jenkins did not return a latest feature build number.")
        response = jenkins_request("GET", f"{FEATURE_JOB_PATH}/{number}/consoleText")
        output = response.text or "(Console output is empty.)"
        output = output[-CONSOLE_LOG_LIMIT:].replace("```", "` ` `")
        message = (
            f"Console output for *{FEATURE_JOB_NAME}* build *#{number}* "
            f"(last {len(output)} characters):\n```{output}```"
        )
        respond(response_type="ephemeral", text=message)
    except JenkinsAPIError as exc:
        logger.exception("Slack /build-feature-log failed")
        respond(response_type="ephemeral", text=f"Could not fetch feature build log: {exc}")


if __name__ == "__main__":
    LOG.info("Starting combined Jenkins AI Slack bot")
    SocketModeHandler(app, SLACK_APP_TOKEN).start()
