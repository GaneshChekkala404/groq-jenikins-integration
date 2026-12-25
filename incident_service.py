"""FastAPI incident store and human-approved, allowlisted Jenkins retry service."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlparse

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from settings import BASE_DIR, csv_env, jenkins_credentials, load_project_environment


load_project_environment()

LOG = logging.getLogger("jenkins-ai-incident-service")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

DB_PATH = Path(os.getenv("INCIDENT_DB_PATH", str(BASE_DIR / "ai_incidents.db")))
INCIDENT_TTL_HOURS = max(1, int(os.getenv("INCIDENT_TTL_HOURS", "24")))
JENKINS_RETRY_ALLOWED_JOBS = csv_env("JENKINS_RETRY_ALLOWED_JOBS")
SLACK_ALLOWED_USER_IDS = csv_env("SLACK_ALLOWED_USER_IDS")
HTTP_TIMEOUT = float(os.getenv("JENKINS_HTTP_TIMEOUT", "20"))
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID", "C0CV0F3NNMV")

app = FastAPI(
    title="Jenkins AI Incident Service",
    version="2.1.0",
    description=(
        "Stores AI-generated build analysis and executes only a fixed, human-approved "
        "Jenkins retry action. Model output is never treated as executable code."
    ),
)


class AnalysisPayload(BaseModel):
    failure_category: str = Field(min_length=1, max_length=64)
    root_cause: str = Field(min_length=1, max_length=2000)
    evidence: list[str] = Field(default_factory=list, max_length=5)
    recommended_action: str = Field(min_length=1, max_length=1500)
    fix_plan: list[str] = Field(default_factory=list, max_length=5)
    confidence: float = Field(ge=0.0, le=1.0)
    retry_safe: bool = False


class IncidentCreate(BaseModel):
    job_name: str = Field(min_length=1, max_length=255)
    build_number: int = Field(gt=0)
    build_result: Literal["FAILURE", "UNSTABLE"]
    build_url: str = Field(default="", max_length=2000)
    analysis: AnalysisPayload
    proposed_action: Literal["RETRY_BUILD", "MANUAL_REVIEW"]
    action_reason: str = Field(min_length=1, max_length=1500)
    log_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    job_is_parameterized: bool = False


class DecisionRequest(BaseModel):
    slack_user_id: str | None = Field(default=None, max_length=64)


class RetryVerificationUpdate(BaseModel):
    status: Literal["RETRY_RUNNING", "RETRY_SUCCEEDED", "RETRY_FAILED", "RETRY_UNVERIFIED"]
    retry_build_number: int | None = Field(default=None, gt=0)
    retry_build_url: str = Field(default="", max_length=2000)
    retry_result: str = Field(default="", max_length=32)
    execution_error: str = Field(default="", max_length=1000)


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


@contextmanager
def db_session():
    """Commit on success, roll back on failure, and always close the connection."""
    connection = connect_db()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_db() -> None:
    with db_session() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS incidents (
                incident_id TEXT PRIMARY KEY,
                job_name TEXT NOT NULL,
                build_number INTEGER NOT NULL,
                build_result TEXT NOT NULL,
                build_url TEXT NOT NULL DEFAULT '',
                failure_category TEXT NOT NULL,
                root_cause TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                fix_plan_json TEXT NOT NULL DEFAULT '[]',
                recommendation TEXT NOT NULL,
                confidence REAL NOT NULL,
                retry_safe INTEGER NOT NULL,
                proposed_action TEXT NOT NULL,
                action_reason TEXT NOT NULL,
                job_is_parameterized INTEGER NOT NULL,
                log_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                approved_by TEXT,
                queue_url TEXT,
                retry_build_number INTEGER,
                retry_build_url TEXT,
                retry_result TEXT,
                execution_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                UNIQUE(job_name, build_number)
            )
            """
        )
        # Migrate databases created by the earlier v2 schema without dropping history.
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(incidents)").fetchall()
        }
        if "fix_plan_json" not in columns:
            connection.execute(
                "ALTER TABLE incidents ADD COLUMN fix_plan_json TEXT NOT NULL DEFAULT '[]'"
            )
        for column, definition in {
            "retry_build_number": "INTEGER",
            "retry_build_url": "TEXT",
            "retry_result": "TEXT",
        }.items():
            if column not in columns:
                connection.execute(f"ALTER TABLE incidents ADD COLUMN {column} {definition}")

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status)"
        )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_incident(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["evidence"] = json.loads(item.pop("evidence_json"))
    item["fix_plan"] = json.loads(item.pop("fix_plan_json", "[]"))
    item["retry_safe"] = bool(item["retry_safe"])
    item["job_is_parameterized"] = bool(item["job_is_parameterized"])
    return item


def get_incident_or_404(connection: sqlite3.Connection, incident_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM incidents WHERE incident_id=?", (incident_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return row


def slack_safe_text(value: object, limit: int) -> str:
    """Escape untrusted AI/log text before rendering it as Slack mrkdwn."""
    text = str(value)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text[:limit]


def notify_slack(incident: dict) -> bool:
    """Post the incident through the Slack Web API; API storage is not rolled back."""
    token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if not token:
        LOG.warning("SLACK_BOT_TOKEN is not configured; incident was stored without Slack notification.")
        return False

    try:
        from slack_sdk import WebClient

        safe_job_name = slack_safe_text(incident["job_name"], 200)
        safe_root_cause = slack_safe_text(incident["root_cause"], 2000)
        safe_evidence = "\n".join(
            f"• {slack_safe_text(item, 350)}" for item in incident["evidence"][:5]
        )[:2400]
        safe_recommendation = slack_safe_text(incident["recommendation"], 1500)
        safe_fix_plan = "\n".join(
            f"{index + 1}. {slack_safe_text(item, 350)}"
            for index, item in enumerate(incident.get("fix_plan", [])[:5])
        )[:2400]

        blocks = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"Jenkins incident: {safe_job_name}",
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Build*\n#{incident['build_number']}"},
                    {"type": "mrkdwn", "text": f"*Result*\n{incident['build_result']}"},
                    {"type": "mrkdwn", "text": f"*Failure category*\n{slack_safe_text(incident['failure_category'], 64)}"},
                    {"type": "mrkdwn", "text": f"*Confidence*\n{incident['confidence']:.0%}"},
                    {"type": "mrkdwn", "text": f"*Proposed action*\n{incident['proposed_action']}"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*AI root-cause analysis*\n{safe_root_cause}",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Evidence*\n" + safe_evidence,
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Recommendation*\n{safe_recommendation}",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Proposed fix plan*\n"
                    + (safe_fix_plan or "No safe, specific fix steps could be determined from the available evidence."),
                },
            },
        ]

        if incident["proposed_action"] == "RETRY_BUILD":
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Approve one retry"},
                            "style": "primary",
                            "action_id": "approve_incident",
                            "value": incident["incident_id"],
                            "confirm": {
                                "title": {"type": "plain_text", "text": "Approve one retry?"},
                                "text": {
                                    "type": "mrkdwn",
                                    "text": "This queues one retry of the original Jenkins job. It does not guarantee that the build will pass.",
                                },
                                "confirm": {"type": "plain_text", "text": "Approve retry"},
                                "deny": {"type": "plain_text", "text": "Cancel"},
                            },
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Reject"},
                            "style": "danger",
                            "action_id": "reject_incident",
                            "value": incident["incident_id"],
                        },
                    ],
                }
            )
        else:
            blocks.append(
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": "No automated retry is available for this incident. Manual investigation is required.",
                        }
                    ],
                }
            )

        client = WebClient(token=token, timeout=10)
        client.chat_postMessage(
            channel=SLACK_CHANNEL_ID,
            text=(
                f"Jenkins incident {safe_job_name} #{incident['build_number']}: "
                f"{incident['proposed_action']}"
            ),
            blocks=blocks,
        )
        return True
    except Exception:
        LOG.exception("Slack notification failed for incident %s", incident["incident_id"])
        return False


def jenkins_job_path(job_name: str) -> str:
    parts = [part for part in job_name.split("/") if part]
    if not parts:
        raise RuntimeError("Incident has an empty Jenkins job name.")
    return "/".join(f"job/{quote(part, safe='')}" for part in parts)


def queue_one_retry(job_name: str, build_number: int, expected_result: str) -> str:
    """Revalidate the exact failed build, then queue one fixed Jenkins build action."""
    if job_name not in JENKINS_RETRY_ALLOWED_JOBS:
        raise RuntimeError("The Jenkins job is not in JENKINS_RETRY_ALLOWED_JOBS.")

    base_url, user, token = jenkins_credentials()
    job_path = jenkins_job_path(job_name)

    with httpx.Client(
        auth=(user, token),
        timeout=HTTP_TIMEOUT,
        follow_redirects=False,
    ) as client:
        job_response = client.get(
            f"{base_url}/{job_path}/api/json",
            params={"tree": "property[_class,parameterDefinitions[name]]"},
        )
        job_response.raise_for_status()
        properties = job_response.json().get("property", [])
        is_parameterized = any(
            item.get("_class") == "hudson.model.ParametersDefinitionProperty"
            or item.get("parameterDefinitions")
            for item in properties
        )
        if is_parameterized:
            raise RuntimeError("Parameterized Jenkins jobs are not eligible for automatic retry.")

        build_response = client.get(
            f"{base_url}/{job_path}/{build_number}/api/json",
            params={"tree": "number,result,building"},
        )
        build_response.raise_for_status()
        build = build_response.json()
        if build.get("building"):
            raise RuntimeError("The original Jenkins build is still running.")
        if str(build.get("result") or "").upper() != expected_result:
            raise RuntimeError("The original Jenkins build result changed; retry was blocked.")
        if expected_result not in {"FAILURE", "UNSTABLE"}:
            raise RuntimeError("Only FAILURE or UNSTABLE builds may be retried.")

        trigger = client.post(f"{base_url}/{job_path}/build")
        if trigger.status_code not in {200, 201, 202, 302}:
            detail = " ".join(trigger.text.split())[:250]
            raise RuntimeError(
                f"Jenkins rejected the retry request (HTTP {trigger.status_code}). {detail}"
            )

        location = trigger.headers.get("Location", "")
        if not location:
            raise RuntimeError("Jenkins accepted no identifiable queue location; retry was not confirmed.")
        parsed = urlparse(location)
        if parsed.netloc and parsed.netloc != urlparse(base_url).netloc:
            raise RuntimeError("Jenkins returned a queue URL outside the configured Jenkins host.")
        return location if parsed.netloc else f"{base_url}{parsed.path}"


@app.on_event("startup")
def startup() -> None:
    initialize_db()


@app.get("/health")
def health() -> dict:
    with db_session() as connection:
        connection.execute("SELECT 1")
    return {"status": "ok", "service": "jenkins-ai-incident-service", "version": "2.1.0"}


@app.get("/")
def root() -> dict:
    return {
        "service": "Jenkins AI Incident Service",
        "version": "2.1.0",
        "workflow": "analyze -> propose -> human approval -> allowlisted retry -> audit",
    }


@app.post("/incidents")
def create_incident(payload: IncidentCreate) -> dict:
    now = utc_now()
    expires = now.timestamp() + INCIDENT_TTL_HOURS * 3600
    expires_at = datetime.fromtimestamp(expires, timezone.utc).isoformat()
    incident_id = str(uuid.uuid4())
    analysis = payload.analysis
    proposed_action = payload.proposed_action
    action_reason = payload.action_reason

    # Defense in depth: never trust the monitor's proposed action blindly.
    # Recompute the retry eligibility from the persisted evidence.
    retry_is_safe = (
        payload.build_result in {"FAILURE", "UNSTABLE"}
        and payload.job_name in JENKINS_RETRY_ALLOWED_JOBS
        and not payload.job_is_parameterized
        and analysis.failure_category.upper() == "INFRASTRUCTURE"
        and analysis.confidence >= 0.85
        and analysis.retry_safe is True
        and bool(analysis.evidence)
    )
    if proposed_action == "RETRY_BUILD" and not retry_is_safe:
        proposed_action = "MANUAL_REVIEW"
        action_reason = (
            "The incident service downgraded the retry proposal because one or more "
            "independent safety checks did not pass."
        )

    record = {
        "incident_id": incident_id,
        "job_name": payload.job_name,
        "build_number": payload.build_number,
        "build_result": payload.build_result,
        "build_url": payload.build_url,
        "failure_category": analysis.failure_category.upper(),
        "root_cause": analysis.root_cause,
        "evidence_json": json.dumps(analysis.evidence),
        "fix_plan_json": json.dumps(analysis.fix_plan),
        "recommendation": analysis.recommended_action,
        "confidence": analysis.confidence,
        "retry_safe": int(analysis.retry_safe),
        "proposed_action": proposed_action,
        "action_reason": action_reason,
        "job_is_parameterized": int(payload.job_is_parameterized),
        "log_sha256": payload.log_sha256,
        "status": "PENDING",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "expires_at": expires_at,
    }

    with db_session() as connection:
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO incidents (
                incident_id, job_name, build_number, build_result, build_url,
                failure_category, root_cause, evidence_json, fix_plan_json, recommendation,
                confidence, retry_safe, proposed_action, action_reason,
                job_is_parameterized, log_sha256, status, created_at,
                updated_at, expires_at
            ) VALUES (
                :incident_id, :job_name, :build_number, :build_result, :build_url,
                :failure_category, :root_cause, :evidence_json, :fix_plan_json, :recommendation,
                :confidence, :retry_safe, :proposed_action, :action_reason,
                :job_is_parameterized, :log_sha256, :status, :created_at,
                :updated_at, :expires_at
            )
            """,
            record,
        )
        row = connection.execute(
            "SELECT * FROM incidents WHERE job_name=? AND build_number=?",
            (payload.job_name, payload.build_number),
        ).fetchone()

    incident = serialize_incident(row)
    created = cursor.rowcount == 1
    slack_notified = notify_slack(incident) if created else False
    incident["created"] = created
    incident["slack_notified"] = slack_notified
    return incident


@app.get("/retry-builds")
def get_retry_build_origin(job_name: str, build_number: int) -> dict:
    """Identify builds already consumed as the one approved retry of an incident."""
    if build_number <= 0:
        raise HTTPException(status_code=422, detail="Build number must be positive.")
    with db_session() as connection:
        row = connection.execute(
            """
            SELECT incident_id
            FROM incidents
            WHERE job_name=? AND retry_build_number=?
            LIMIT 1
            """,
            (job_name, build_number),
        ).fetchone()
    return {
        "is_retry": row is not None,
        "source_incident_id": row["incident_id"] if row else None,
    }


@app.get("/incidents")
def list_incidents(limit: int = 50, status: str | None = None) -> list[dict]:
    limit = min(max(limit, 1), 200)
    with db_session() as connection:
        if status:
            rows = connection.execute(
                "SELECT * FROM incidents WHERE status=? ORDER BY created_at DESC LIMIT ?",
                (status.upper(), limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [serialize_incident(row) for row in rows]


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: str) -> dict:
    with db_session() as connection:
        row = get_incident_or_404(connection, incident_id)
    return serialize_incident(row)


@app.post("/incidents/{incident_id}/approve")
def approve_incident(incident_id: str, decision: DecisionRequest) -> dict:
    actor = (decision.slack_user_id or "").strip()
    if not actor or actor not in SLACK_ALLOWED_USER_IDS:
        raise HTTPException(status_code=403, detail="Slack user is not authorized to approve remediation.")

    now = utc_now().isoformat()
    with db_session() as connection:
        row = get_incident_or_404(connection, incident_id)
        if row["status"] != "PENDING":
            raise HTTPException(status_code=409, detail="Incident is no longer pending.")
        if row["expires_at"] < now:
            connection.execute(
                "UPDATE incidents SET status='EXPIRED', updated_at=? WHERE incident_id=?",
                (now, incident_id),
            )
            connection.commit()
            raise HTTPException(status_code=409, detail="Incident approval has expired.")
        if row["proposed_action"] != "RETRY_BUILD":
            raise HTTPException(
                status_code=409,
                detail="This incident has no automated remediation to approve.",
            )
        if row["job_name"] not in JENKINS_RETRY_ALLOWED_JOBS:
            raise HTTPException(status_code=409, detail="The Jenkins job is not retry-allowlisted.")
        if row["failure_category"] != "INFRASTRUCTURE":
            raise HTTPException(status_code=409, detail="Only infrastructure failures may be retried.")
        if row["confidence"] < 0.85 or not row["retry_safe"]:
            raise HTTPException(status_code=409, detail="The retry safety threshold is no longer satisfied.")
        try:
            evidence = json.loads(row["evidence_json"])
        except (TypeError, ValueError):
            evidence = []
        if not isinstance(evidence, list) or not evidence:
            raise HTTPException(status_code=409, detail="Retry evidence is missing.")
        if row["job_is_parameterized"]:
            raise HTTPException(
                status_code=409,
                detail="Parameterized jobs cannot be retried by this implementation.",
            )
        if row["retry_count"] >= 1:
            raise HTTPException(status_code=409, detail="The one-retry limit has been used.")

        cursor = connection.execute(
            """
            UPDATE incidents
            SET status='EXECUTING', retry_count=1, approved_by=?, updated_at=?
            WHERE incident_id=? AND status='PENDING' AND retry_count=0
            """,
            (
                actor,
                now,
                incident_id,
            ),
        )
        if cursor.rowcount != 1:
            raise HTTPException(status_code=409, detail="Incident was already actioned.")
        job_name = row["job_name"]
        build_number = row["build_number"]
        build_result = row["build_result"]

    try:
        queue_url = queue_one_retry(job_name, build_number, build_result)
    except Exception as exc:
        LOG.exception("Approved retry failed for incident %s", incident_id)
        with db_session() as connection:
            connection.execute(
                """
                UPDATE incidents
                SET status='FAILED', execution_error=?, updated_at=?
                WHERE incident_id=? AND status='EXECUTING'
                """,
                (str(exc)[:1000], utc_now().isoformat(), incident_id),
            )
        raise HTTPException(status_code=502, detail="Retry request failed; see incident audit record.")

    with db_session() as connection:
        connection.execute(
            """
            UPDATE incidents
            SET status='RETRY_QUEUED', queue_url=?, updated_at=?
            WHERE incident_id=? AND status='EXECUTING'
            """,
            (queue_url, utc_now().isoformat(), incident_id),
        )
        row = get_incident_or_404(connection, incident_id)
    return serialize_incident(row)


@app.post("/incidents/{incident_id}/reject")
def reject_incident(incident_id: str, decision: DecisionRequest) -> dict:
    actor = (decision.slack_user_id or "").strip()
    if not actor or actor not in SLACK_ALLOWED_USER_IDS:
        raise HTTPException(status_code=403, detail="Slack user is not authorized to reject remediation.")

    now = utc_now().isoformat()
    with db_session() as connection:
        row = get_incident_or_404(connection, incident_id)
        if row["status"] != "PENDING":
            raise HTTPException(status_code=409, detail="Incident is no longer pending.")
        cursor = connection.execute(
            """
            UPDATE incidents
            SET status='REJECTED', approved_by=?, updated_at=?
            WHERE incident_id=? AND status='PENDING'
            """,
            (actor, now, incident_id),
        )
        if cursor.rowcount != 1:
            raise HTTPException(status_code=409, detail="Incident was already actioned.")
        updated = get_incident_or_404(connection, incident_id)
    return serialize_incident(updated)


@app.post("/incidents/{incident_id}/retry-status")
def update_retry_status(incident_id: str, update: RetryVerificationUpdate) -> dict:
    """Record monitor-verified progress of the one approved Jenkins retry."""
    now = utc_now().isoformat()
    with db_session() as connection:
        row = get_incident_or_404(connection, incident_id)
        current = row["status"]
        allowed_transitions = {
            "RETRY_QUEUED": {"RETRY_RUNNING", "RETRY_SUCCEEDED", "RETRY_FAILED", "RETRY_UNVERIFIED"},
            "RETRY_RUNNING": {"RETRY_RUNNING", "RETRY_SUCCEEDED", "RETRY_FAILED", "RETRY_UNVERIFIED"},
        }
        if update.status not in allowed_transitions.get(current, set()):
            raise HTTPException(
                status_code=409,
                detail=f"Cannot change retry status from {current} to {update.status}.",
            )
        if (
            row["retry_build_number"] is not None
            and update.retry_build_number != row["retry_build_number"]
        ):
            raise HTTPException(
                status_code=409,
                detail="The retry build number is immutable once Jenkins assigns it.",
            )
        if update.status in {"RETRY_RUNNING", "RETRY_SUCCEEDED"}:
            if update.retry_build_number is None:
                raise HTTPException(
                    status_code=422,
                    detail="A retry build number is required once Jenkins assigns an executable.",
                )

        connection.execute(
            """
            UPDATE incidents
            SET status=?, retry_build_number=?, retry_build_url=?, retry_result=?,
                execution_error=?, updated_at=?
            WHERE incident_id=? AND status=?
            """,
            (
                update.status,
                update.retry_build_number,
                update.retry_build_url,
                update.retry_result,
                update.execution_error,
                now,
                incident_id,
                current,
            ),
        )
        updated = get_incident_or_404(connection, incident_id)
    return serialize_incident(updated)
