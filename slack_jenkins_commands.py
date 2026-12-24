"""Slack slash commands for a private Jenkins instance.

Commands:
  /build          Queue a build of the configured Jenkins job.
  /build-status   Show the latest build result.
  /build-log      Show the latest build's console output.

Run this as a separate Socket Mode app process. It does not invoke Groq and
never accepts a job name, URL, or shell command from Slack input.
"""
from __future__ import annotations

import logging
import os
from urllib.parse import quote, urlparse

import httpx
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
LOG = logging.getLogger("slack-jenkins-commands")

SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_APP_TOKEN = os.environ["SLACK_APP_TOKEN"]
JENKINS_URL = os.environ["JENKINS_URL"].rstrip("/")
JENKINS_USER = os.environ["JENKINS_USER"]
JENKINS_API_TOKEN = os.environ["JENKINS_API_TOKEN"]
JENKINS_JOB_NAME = os.getenv("JENKINS_JOB_NAME", "groq-jenikins-integration")
ALLOWED_USER_IDS = {
    value.strip()
    for value in os.getenv("SLACK_ALLOWED_USER_IDS", "").split(",")
    if value.strip()
}
CONSOLE_LOG_LIMIT = int(os.getenv("JENKINS_CONSOLE_LOG_LIMIT", "3500"))
HTTP_TIMEOUT = float(os.getenv("JENKINS_HTTP_TIMEOUT", "15"))

if not ALLOWED_USER_IDS:
    raise RuntimeError("SLACK_ALLOWED_USER_IDS must contain at least one Slack user ID")

parsed_jenkins_url = urlparse(JENKINS_URL)
if parsed_jenkins_url.scheme not in {"http", "https"} or not parsed_jenkins_url.netloc:
    raise RuntimeError("JENKINS_URL must be an absolute HTTP(S) URL")

JOB_PATH = "/".join(
    f"job/{quote(part, safe='')}" for part in JENKINS_JOB_NAME.split("/") if part
)
if not JOB_PATH:
    raise RuntimeError("JENKINS_JOB_NAME cannot be empty")

app = App(token=SLACK_BOT_TOKEN)


class JenkinsAPIError(RuntimeError):
    """Raised when Jenkins returns an unexpected response."""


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
        raise JenkinsAPIError(f"Could not reach Jenkins: {exc.__class__.__name__}") from exc

    if response.status_code in (401, 403):
        raise JenkinsAPIError(
            "Jenkins authentication/authorization failed. Check the service account, "
            "API token, job permissions, and whether this Jenkins requires a crumb."
        )
    if response.status_code >= 400:
        raise JenkinsAPIError(f"Jenkins returned HTTP {response.status_code}")
    return response


def authorized(user_id: str, respond) -> bool:
    if user_id in ALLOWED_USER_IDS:
        return True
    respond(
        response_type="ephemeral",
        text="You are not authorized to run Jenkins commands.",
    )
    LOG.warning("Rejected Jenkins slash command from unauthorized Slack user %s", user_id)
    return False


def latest_build() -> dict:
    response = jenkins_request(
        "GET",
        f"{JOB_PATH}/lastBuild/api/json",
        params={"tree": "number,result,building,url,timestamp,duration"},
    )
    try:
        return response.json()
    except ValueError as exc:
        raise JenkinsAPIError("Jenkins returned invalid build metadata") from exc


@app.command("/build")
def build_command(ack, body, respond, logger):
    ack()
    if not authorized(body.get("user_id", ""), respond):
        return

    try:
        response = jenkins_request("POST", f"{JOB_PATH}/build")
        queue_url = response.headers.get("Location", "")
        queue_path = urlparse(queue_url).path if queue_url else ""
        if queue_url:
            parsed_queue = urlparse(queue_url)
            if parsed_queue.netloc and parsed_queue.netloc != parsed_jenkins_url.netloc:
                raise JenkinsAPIError("Jenkins returned an unexpected queue URL")
        if not queue_path:
            queue_path = "queue/"
        respond(
            response_type="ephemeral",
            text=(
                f"Build request accepted for *{JENKINS_JOB_NAME}*. "
                f"Queue: {queue_path}"
            ),
        )
    except JenkinsAPIError as exc:
        logger.exception("Jenkins build trigger failed")
        respond(response_type="ephemeral", text=f"Build trigger failed: {exc}")


@app.command("/build-status")
def build_status_command(ack, body, respond, logger):
    ack()
    if not authorized(body.get("user_id", ""), respond):
        return

    try:
        build = latest_build()
        number = build.get("number", "unknown")
        result = build.get("result") or ("RUNNING" if build.get("building") else "UNKNOWN")
        url = build.get("url", "")
        text = f"Latest build for *{JENKINS_JOB_NAME}*: *#{number}* | *{result}*"
        if url:
            text += f"\n<{url}|Open build>"
        respond(response_type="ephemeral", text=text)
    except JenkinsAPIError as exc:
        logger.exception("Jenkins status lookup failed")
        respond(response_type="ephemeral", text=f"Could not fetch build status: {exc}")


@app.command("/build-log")
def build_log_command(ack, body, respond, logger):
    ack()
    if not authorized(body.get("user_id", ""), respond):
        return

    try:
        build = latest_build()
        number = build.get("number")
        if number is None:
            raise JenkinsAPIError("Jenkins did not return a latest build number")
        response = jenkins_request("GET", f"{JOB_PATH}/{number}/consoleText")
        output = response.text or "(Console output is empty.)"
        if len(output) > CONSOLE_LOG_LIMIT:
            output = "... [earlier output truncated] ...\n" + output[-CONSOLE_LOG_LIMIT:]
        respond(
            response_type="ephemeral",
            text=f"Console output for *{JENKINS_JOB_NAME}* build *#{number}*:",
            blocks=[
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"Console output for *{JENKINS_JOB_NAME}* build *#{number}*:",
                    },
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"\\`\\`\\`{output}\\`\\`\\`"},
                },
            ],
        )
    except JenkinsAPIError as exc:
        logger.exception("Jenkins console log lookup failed")
        respond(response_type="ephemeral", text=f"Could not fetch build log: {exc}")


if __name__ == "__main__":
    LOG.info("Starting Jenkins Slack command handler for job %s", JENKINS_JOB_NAME)
    SocketModeHandler(app, SLACK_APP_TOKEN).start()
