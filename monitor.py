"""Poll Jenkins builds, analyze failures with Groq, and create incidents."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from ai_analyzer import analyze_build_failure
from retry_policy import choose_remediation
from settings import BASE_DIR, csv_env, jenkins_credentials, load_project_environment


load_project_environment()

LOG = logging.getLogger("jenkins-ai-monitor")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

JENKINS_URL, JENKINS_USER, JENKINS_TOKEN = jenkins_credentials()
def normalize_legacy_job_name(value: str) -> str:
    return "groq-jenkins-integration" if value == "groq-jenikins-integration" else value


MONITOR_JOBS = {
    normalize_legacy_job_name(name)
    for name in csv_env(
        "JENKINS_MONITOR_JOBS",
        "groq-jenkins-integration,ai-failure-analysis-remediation",
    )
}
RETRY_ALLOWED_JOBS = csv_env("JENKINS_RETRY_ALLOWED_JOBS")
POLL_INTERVAL = max(15, int(os.getenv("JENKINS_POLL_INTERVAL", "60")))
HTTP_TIMEOUT = float(os.getenv("JENKINS_HTTP_TIMEOUT", "20"))
INCIDENT_API = os.getenv("INCIDENT_API", "http://127.0.0.1:8090").rstrip("/")
STATE_DB = Path(os.getenv("MONITOR_STATE_DB", str(BASE_DIR / "monitor_state.db")))


def jenkins_job_path(job_name: str) -> str:
    parts = [part for part in job_name.split("/") if part]
    if not parts:
        raise ValueError("Jenkins job name cannot be empty.")
    return "/".join(f"job/{quote(part, safe='')}" for part in parts)


def jenkins_get(path: str, *, params: dict | None = None) -> httpx.Response:
    response = httpx.get(
        f"{JENKINS_URL}/{path.lstrip('/')}",
        auth=(JENKINS_USER, JENKINS_TOKEN),
        params=params,
        timeout=HTTP_TIMEOUT,
        follow_redirects=False,
    )
    response.raise_for_status()
    return response


def initialize_state() -> None:
    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(STATE_DB) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_builds (
                job_name TEXT NOT NULL,
                build_number INTEGER NOT NULL,
                incident_id TEXT,
                processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (job_name, build_number)
            )
            """
        )


def build_already_processed(job_name: str, build_number: int) -> bool:
    with sqlite3.connect(STATE_DB) as connection:
        row = connection.execute(
            "SELECT 1 FROM processed_builds WHERE job_name=? AND build_number=?",
            (job_name, build_number),
        ).fetchone()
    return row is not None


def has_processed_builds(job_name: str) -> bool:
    with sqlite3.connect(STATE_DB) as connection:
        row = connection.execute(
            "SELECT 1 FROM processed_builds WHERE job_name=? LIMIT 1",
            (job_name,),
        ).fetchone()
    return row is not None


def mark_build_processed(job_name: str, build_number: int, incident_id: str | None) -> None:
    with sqlite3.connect(STATE_DB) as connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO processed_builds
                (job_name, build_number, incident_id)
            VALUES (?, ?, ?)
            """,
            (job_name, build_number, incident_id),
        )


def get_job_parameterization(job_path: str) -> bool:
    response = jenkins_get(
        f"{job_path}/api/json",
        params={"tree": "property[_class,parameterDefinitions[name]]"},
    )
    properties = response.json().get("property", [])
    return any(
        item.get("_class") == "hudson.model.ParametersDefinitionProperty"
        or item.get("parameterDefinitions")
        for item in properties
    )


def get_build_history(job_path: str, job_name: str, *, page_size: int = 100) -> list[dict]:
    """Fetch recent history, paging backwards until it overlaps recorded builds."""
    builds: list[dict] = []
    start = 0
    found_processed_overlap = False
    first_scan = not has_processed_builds(job_name)

    while True:
        response = jenkins_get(
            f"{job_path}/api/json",
            params={"tree": f"builds[number,result,building,url,timestamp]{{{start},{start + page_size}}}"},
        )
        page = response.json().get("builds", [])
        if not isinstance(page, list) or not page:
            break
        builds.extend(page)

        # Stop only when the entire page is already recorded. A partially
        # processed page may still contain an older build that just completed.
        page_is_fully_processed = (
            False
            if first_scan
            else all(
                item.get("number") is not None
                and build_already_processed(job_name, int(item["number"]))
                for item in page
            )
        )
        if page_is_fully_processed:
            found_processed_overlap = True
        if first_scan or found_processed_overlap or len(page) < page_size:
            break
        start += page_size

    return sorted(
        (item for item in builds if item.get("number") is not None),
        key=lambda item: int(item["number"]),
    )


def baseline_historical_builds(job_name: str, builds: list[dict]) -> None:
    """Mark old completed history as baseline on first startup to avoid alert floods.

    The newest completed build is deliberately left unprocessed so it can be
    analyzed immediately. Builds still running are also left unprocessed and
    will be handled once Jenkins reports a final result.
    """
    if has_processed_builds(job_name) or not builds:
        return

    completed_numbers = [
        int(item["number"])
        for item in builds
        if item.get("number") is not None
        and not item.get("building")
        and item.get("result")
    ]
    if not completed_numbers:
        return

    newest_completed = max(completed_numbers)
    baselined = 0
    for item in builds:
        if item.get("number") is None or item.get("building") or not item.get("result"):
            continue
        number = int(item["number"])
        if number < newest_completed:
            mark_build_processed(job_name, number, None)
            baselined += 1

    if baselined:
        LOG.info(
            "Initial scan for %s: baselined %d older completed build(s); "
            "the newest completed build remains eligible for analysis.",
            job_name,
            baselined,
        )


def create_manual_fallback(exc: Exception) -> dict:
    """Keep an incident visible even when Groq is temporarily unavailable."""
    return {
        "failure_category": "UNKNOWN",
        "root_cause": (
            "Automated analysis could not be completed. The build failed, but the "
            "analysis service did not return a validated diagnosis."
        ),
        "evidence": [],
        "recommended_action": (
            "Review the Jenkins console output manually. Do not retry until the "
            "first actionable error and its cause are understood."
        ),
        "fix_plan": [
            "Find the first actionable error or exception in the Jenkins console output.",
            "Identify whether the cause is application code, configuration, dependency resolution, or agent infrastructure.",
            "Correct or verify the underlying cause before starting another build.",
        ],
        "confidence": 0.0,
        "retry_safe": False,
        "analysis_error": type(exc).__name__,
    }


def get_retry_build_origin(job_name: str, build_number: int) -> str | None:
    response = httpx.get(
        f"{INCIDENT_API}/retry-builds",
        params={"job_name": job_name, "build_number": build_number},
        timeout=HTTP_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("is_retry") is True:
        return str(payload.get("source_incident_id") or "")
    return None


def process_build(job_name: str, build: dict) -> bool:
    """Return True when handled; False when this build must block later builds."""
    build_number = int(build["number"])
    result = str(build.get("result") or "").upper()

    # Jenkins build numbers are ordered. Never advance past an unfinished build.
    if build.get("building") or not result:
        LOG.info("Build %s #%s is not complete; pausing this job's history scan.", job_name, build_number)
        return False
    if build_already_processed(job_name, build_number):
        return True
    if result not in {"FAILURE", "UNSTABLE"}:
        mark_build_processed(job_name, build_number, None)
        LOG.info("Recorded %s #%s with result %s; no incident required.", job_name, build_number, result)
        return True

    try:
        retry_source = get_retry_build_origin(job_name, build_number)
        if retry_source is not None:
            mark_build_processed(job_name, build_number, retry_source or None)
            LOG.info(
                "Skipping new remediation proposal for %s #%s because it is already "
                "the approved retry of incident %s.",
                job_name,
                build_number,
                retry_source or "unknown",
            )
            return True

        build_url = str(build.get("url") or "")
        job_path = jenkins_job_path(job_name)
        job_is_parameterized = get_job_parameterization(job_path)
        log_response = jenkins_get(f"{job_path}/{build_number}/consoleText")
        console_log = log_response.text or ""
        log_digest = hashlib.sha256(console_log.encode("utf-8", errors="replace")).hexdigest()

        try:
            analysis = analyze_build_failure(
                job_name=job_name,
                build_number=build_number,
                build_result=result,
                console_log=console_log,
            )
        except Exception as exc:
            LOG.exception("Groq analysis failed for %s #%s", job_name, build_number)
            analysis = create_manual_fallback(exc)

        action, action_reason = choose_remediation(
            analysis,
            build_result=result,
            job_name=job_name,
            job_is_parameterized=job_is_parameterized,
            allowed_jobs=RETRY_ALLOWED_JOBS,
        )

        incident_payload = {
            "job_name": job_name,
            "build_number": build_number,
            "build_result": result,
            "build_url": build_url,
            "analysis": analysis,
            "proposed_action": action,
            "action_reason": action_reason,
            "log_sha256": log_digest,
            "job_is_parameterized": job_is_parameterized,
        }
        response = httpx.post(
            f"{INCIDENT_API}/incidents",
            json=incident_payload,
            timeout=HTTP_TIMEOUT,
        )
        response.raise_for_status()
        incident = response.json()
        mark_build_processed(job_name, build_number, incident.get("incident_id"))
        LOG.info(
            "Processed incident %s for %s #%s; proposed action=%s; created=%s",
            incident.get("incident_id"),
            job_name,
            build_number,
            action,
            incident.get("created", True),
        )
        return True
    except Exception:
        LOG.exception(
            "Could not finish processing %s #%s; it will be retried on the next poll.",
            job_name,
            build_number,
        )
        return False


def update_retry_incident(incident_id: str, payload: dict) -> None:
    response = httpx.post(
        f"{INCIDENT_API}/incidents/{incident_id}/retry-status",
        json=payload,
        timeout=HTTP_TIMEOUT,
    )
    response.raise_for_status()


def queue_item_id(queue_url: str) -> str:
    """Validate the configured Jenkins host/context and extract its numeric queue ID."""
    configured = urlparse(JENKINS_URL)
    queue = urlparse(queue_url)
    if queue.netloc and queue.netloc != configured.netloc:
        raise ValueError("Jenkins queue URL points to an unexpected host.")

    configured_prefix = configured.path.rstrip("/")
    queue_path = queue.path
    if configured_prefix:
        if not queue_path.startswith(configured_prefix + "/"):
            raise ValueError("Jenkins queue URL is outside the configured Jenkins context path.")
        queue_path = queue_path[len(configured_prefix):]

    match = re.fullmatch(r"/queue/item/([0-9]+)/?", queue_path)
    if not match:
        raise ValueError("Jenkins returned an invalid queue item URL.")
    return match.group(1)


def queue_item_api_url(queue_url: str) -> str:
    return f"{JENKINS_URL}/queue/item/{queue_item_id(queue_url)}/api/json"


def find_build_by_queue_id(job_name: str, queue_id: str) -> dict | None:
    """Recover a build after Jenkins has garbage-collected its temporary queue item."""
    response = jenkins_get(
        f"{jenkins_job_path(job_name)}/api/json",
        params={"tree": "builds[number,queueId,result,building,url]{0,500}"},
    )
    builds = response.json().get("builds", [])
    for build in builds:
        if str(build.get("queueId", "")) == str(queue_id):
            return build
    return None


def queue_item_is_pending(queue_id: str) -> bool:
    response = httpx.get(
        f"{JENKINS_URL}/queue/api/json",
        params={"tree": "items[id]"},
        auth=(JENKINS_USER, JENKINS_TOKEN),
        timeout=HTTP_TIMEOUT,
        follow_redirects=False,
    )
    response.raise_for_status()
    items = response.json().get("items", [])
    return any(str(item.get("id", "")) == str(queue_id) for item in items)


def inspect_retry_build(incident: dict, build_number: int, build_url: str = "") -> None:
    response = jenkins_get(
        f"{jenkins_job_path(incident['job_name'])}/{build_number}/api/json",
        params={"tree": "number,result,building,url"},
    )
    build = response.json()
    if build.get("building"):
        LOG.info(
            "Approved retry for incident %s is running as build #%s.",
            incident["incident_id"],
            build_number,
        )
        update_retry_incident(
            incident["incident_id"],
            {
                "status": "RETRY_RUNNING",
                "retry_build_number": build_number,
                "retry_build_url": str(build.get("url") or build_url),
                "retry_result": "",
                "execution_error": "",
            },
        )
        return

    result = str(build.get("result") or "").upper()
    if result == "SUCCESS":
        status = "RETRY_SUCCEEDED"
        error = ""
    else:
        status = "RETRY_FAILED"
        error = f"Approved retry completed with Jenkins result: {result or 'UNKNOWN'}."

    update_retry_incident(
        incident["incident_id"],
        {
            "status": status,
            "retry_build_number": build_number,
            "retry_build_url": str(build.get("url") or build_url),
            "retry_result": result or "UNKNOWN",
            "execution_error": error,
        },
    )
    LOG.info(
        "Retry verification for incident %s completed with status %s.",
        incident["incident_id"],
        status,
    )


def verify_retry_incident(incident: dict) -> None:
    """Resolve a queued retry to a Jenkins build and record its terminal result."""
    incident_id = str(incident["incident_id"])
    status = str(incident.get("status", "")).upper()

    if status == "RETRY_RUNNING":
        build_number = incident.get("retry_build_number")
        if not build_number:
            raise ValueError("RETRY_RUNNING incident has no retry build number.")
        inspect_retry_build(
            incident,
            int(build_number),
            str(incident.get("retry_build_url") or ""),
        )
        return

    if status != "RETRY_QUEUED":
        return

    queue_url = str(incident.get("queue_url") or "")
    try:
        response = httpx.get(
            queue_item_api_url(queue_url),
            auth=(JENKINS_USER, JENKINS_TOKEN),
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
        )
        response.raise_for_status()
        queue_item = response.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise

        # Jenkins queue entries are temporary. Once one starts, it may vanish
        # before the next monitor poll. Recover the build using its persistent
        # queueId property in the job's recent build history.
        queue_id = queue_item_id(queue_url)
        matching_build = find_build_by_queue_id(str(incident["job_name"]), queue_id)
        if matching_build and matching_build.get("number"):
            LOG.info(
                "Recovered Jenkins build #%s for expired queue item %s.",
                matching_build["number"],
                queue_id,
            )
            inspect_retry_build(
                incident,
                int(matching_build["number"]),
                str(matching_build.get("url") or ""),
            )
            return

        # A 404 can also mean the item is still pending on installations with
        # queue API quirks. Keep it pending if it still appears in the live queue.
        if queue_item_is_pending(queue_id):
            return

        update_retry_incident(
            incident_id,
            {
                "status": "RETRY_UNVERIFIED",
                "retry_build_number": None,
                "retry_build_url": "",
                "retry_result": "UNKNOWN_QUEUE_STATE",
                "execution_error": (
                    "Jenkins no longer exposes this queue item and no matching build "
                    "was found in the job's recent history. The retry outcome could "
                    "not be verified; no additional retry was scheduled."
                ),
            },
        )
        LOG.error(
            "Could not correlate expired Jenkins queue item %s to a build for incident %s.",
            queue_id,
            incident_id,
        )
        return

    if queue_item.get("cancelled"):
        why = queue_item.get("why")
        if isinstance(why, dict):
            why = why.get("shortDescription") or why.get("description")
        error = str(why or "Jenkins cancelled the retry queue item.")
        update_retry_incident(
            incident_id,
            {
                "status": "RETRY_FAILED",
                "retry_build_number": None,
                "retry_build_url": "",
                "retry_result": "CANCELLED",
                "execution_error": error[:1000],
            },
        )
        LOG.warning("Jenkins cancelled retry queue item for incident %s.", incident_id)
        return

    executable = queue_item.get("executable")
    if not isinstance(executable, dict) or not executable.get("number"):
        # Jenkins has accepted the request but has not assigned an executor yet.
        return

    build_number = int(executable["number"])
    build_url = str(executable.get("url") or "")
    inspect_retry_build(incident, build_number, build_url)


def verify_queued_retries() -> None:
    """Poll incidents awaiting execution or a terminal retry result."""
    for status in ("RETRY_QUEUED", "RETRY_RUNNING"):
        try:
            response = httpx.get(
                f"{INCIDENT_API}/incidents",
                params={"status": status, "limit": 100},
                timeout=HTTP_TIMEOUT,
            )
            response.raise_for_status()
            incidents = response.json()
            if not isinstance(incidents, list):
                raise ValueError("Incident API returned an invalid incident list.")
        except Exception:
            LOG.exception("Could not retrieve incidents with status %s.", status)
            continue

        for incident in incidents:
            try:
                verify_retry_incident(incident)
            except Exception:
                LOG.exception(
                    "Could not verify retry outcome for incident %s.",
                    incident.get("incident_id", "unknown"),
                )


def poll_once() -> None:
    # Link queued retry items to their Jenkins build before scanning build history.
    # This prevents a fast failed retry from being mistaken for a fresh failure.
    verify_queued_retries()

    for job_name in sorted(MONITOR_JOBS):
        try:
            job_path = jenkins_job_path(job_name)
            builds = get_build_history(job_path, job_name)
            baseline_historical_builds(job_name, builds)
            for build in builds:
                if not process_build(job_name, build):
                    break
        except httpx.HTTPStatusError as exc:
            LOG.error(
                "Jenkins returned HTTP %s while checking %s",
                exc.response.status_code,
                job_name,
            )
        except Exception:
            LOG.exception("Failed to process monitored Jenkins job %s", job_name)


def main() -> None:
    if not MONITOR_JOBS:
        raise RuntimeError("Set JENKINS_MONITOR_JOBS to at least one Jenkins job name.")
    initialize_state()
    LOG.info("Jenkins AI monitor started; monitoring %d configured job(s).", len(MONITOR_JOBS))
    while True:
        poll_once()
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
