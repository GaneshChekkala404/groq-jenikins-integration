import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import incident_service


class IncidentServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = incident_service.DB_PATH
        self.original_retry_jobs = incident_service.JENKINS_RETRY_ALLOWED_JOBS
        self.original_allowed_users = incident_service.SLACK_ALLOWED_USER_IDS
        incident_service.DB_PATH = Path(self.temp_dir.name) / "incidents.db"
        incident_service.JENKINS_RETRY_ALLOWED_JOBS = {"stateless-worker"}
        incident_service.SLACK_ALLOWED_USER_IDS = {"U_ALLOWED"}
        incident_service.initialize_db()

    def tearDown(self):
        incident_service.DB_PATH = self.original_db_path
        incident_service.JENKINS_RETRY_ALLOWED_JOBS = self.original_retry_jobs
        incident_service.SLACK_ALLOWED_USER_IDS = self.original_allowed_users
        self.temp_dir.cleanup()

    def make_payload(self, **overrides):
        values = {
            "job_name": "stateless-worker",
            "build_number": 19,
            "build_result": "FAILURE",
            "build_url": "http://jenkins.example/job/stateless-worker/19/",
            "analysis": {
                "failure_category": "APPLICATION",
                "root_cause": "A deterministic application exception occurred.",
                "evidence": ["Null pointer exception in application code"],
                "recommended_action": "Inspect the failing application code.",
                "fix_plan": ["Locate the exception source.", "Add a regression test."],
                "confidence": 0.97,
                "retry_safe": True,
            },
            "proposed_action": "RETRY_BUILD",
            "action_reason": "The model proposed one retry.",
            "log_sha256": "a" * 64,
            "job_is_parameterized": False,
        }
        values.update(overrides)
        return incident_service.IncidentCreate(**values)

    def test_slack_safe_text_escapes_untrusted_markup(self):
        result = incident_service.slack_safe_text("<!channel> & <script>", 100)
        self.assertEqual(result, "&lt;!channel&gt; &amp; &lt;script&gt;")

    def test_incident_is_persisted_once_per_job_and_build(self):
        payload = self.make_payload()
        with patch.object(incident_service, "notify_slack", return_value=True):
            first = incident_service.create_incident(payload)
            second = incident_service.create_incident(payload)

        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["incident_id"], second["incident_id"])
        self.assertEqual(first["status"], "PENDING")
        self.assertEqual(first["fix_plan"], ["Locate the exception source.", "Add a regression test."])

    def test_api_downgrades_unsafe_retry_proposal_to_manual_review(self):
        with patch.object(incident_service, "notify_slack", return_value=False):
            incident = incident_service.create_incident(self.make_payload())

        self.assertEqual(incident["proposed_action"], "MANUAL_REVIEW")
        self.assertIn("downgraded", incident["action_reason"])

    def test_unauthorized_user_cannot_approve_incident(self):
        with self.assertRaises(HTTPException) as raised:
            incident_service.approve_incident(
                "not-used",
                incident_service.DecisionRequest(slack_user_id="U_UNAUTHORIZED"),
            )

        self.assertEqual(raised.exception.status_code, 403)

    def test_authorized_user_cannot_approve_manual_review_incident(self):
        with patch.object(incident_service, "notify_slack", return_value=False):
            incident = incident_service.create_incident(self.make_payload())

        with self.assertRaises(HTTPException) as raised:
            incident_service.approve_incident(
                incident["incident_id"],
                incident_service.DecisionRequest(slack_user_id="U_ALLOWED"),
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("no automated remediation", raised.exception.detail)

    def make_retryable_incident(self):
        analysis = {
            "failure_category": "INFRASTRUCTURE",
            "root_cause": "Temporary DNS resolution failure.",
            "evidence": ["Could not resolve host"],
            "recommended_action": "Restore DNS and review agent connectivity.",
            "fix_plan": ["Check DNS resolution.", "Confirm agent network connectivity."],
            "confidence": 0.96,
            "retry_safe": True,
        }
        payload = self.make_payload(
            analysis=analysis,
            proposed_action="RETRY_BUILD",
        )
        with patch.object(incident_service, "notify_slack", return_value=False):
            incident = incident_service.create_incident(payload)
        with incident_service.db_session() as connection:
            connection.execute(
                "UPDATE incidents SET status='RETRY_QUEUED', retry_count=1, queue_url=? WHERE incident_id=?",
                ("http://jenkins.example/queue/item/44/", incident["incident_id"]),
            )
        return incident["incident_id"]

    def test_retry_status_can_be_updated_after_jenkins_reports_success(self):
        incident_id = self.make_retryable_incident()

        result = incident_service.update_retry_status(
            incident_id,
            incident_service.RetryVerificationUpdate(
                status="RETRY_SUCCEEDED",
                retry_build_number=20,
                retry_build_url="http://jenkins.example/job/stateless-worker/20/",
                retry_result="SUCCESS",
            ),
        )

        self.assertEqual(result["status"], "RETRY_SUCCEEDED")
        self.assertEqual(result["retry_build_number"], 20)
        self.assertEqual(result["retry_result"], "SUCCESS")

    def test_cancelled_retry_can_fail_before_jenkins_assigns_build_number(self):
        incident_id = self.make_retryable_incident()

        result = incident_service.update_retry_status(
            incident_id,
            incident_service.RetryVerificationUpdate(
                status="RETRY_FAILED",
                retry_result="CANCELLED",
                execution_error="Queue item was cancelled.",
            ),
        )

        self.assertEqual(result["status"], "RETRY_FAILED")
        self.assertIsNone(result["retry_build_number"])

    def test_retry_build_lineage_is_queryable_by_job_and_build(self):
        incident_id = self.make_retryable_incident()
        with incident_service.db_session() as connection:
            connection.execute(
                "UPDATE incidents SET retry_build_number=? WHERE incident_id=?",
                (20, incident_id),
            )

        result = incident_service.get_retry_build_origin(
            job_name="stateless-worker",
            build_number=20,
        )

        self.assertTrue(result["is_retry"])
        self.assertEqual(result["source_incident_id"], incident_id)

    def test_retry_build_number_cannot_change_after_assignment(self):
        incident_id = self.make_retryable_incident()
        with incident_service.db_session() as connection:
            connection.execute(
                "UPDATE incidents SET retry_build_number=? WHERE incident_id=?",
                (20, incident_id),
            )

        with self.assertRaises(HTTPException) as raised:
            incident_service.update_retry_status(
                incident_id,
                incident_service.RetryVerificationUpdate(
                    status="RETRY_SUCCEEDED",
                    retry_build_number=21,
                    retry_result="SUCCESS",
                ),
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("immutable", raised.exception.detail)

    def test_retry_outcome_can_be_recorded_as_unverified_without_build_number(self):
        incident_id = self.make_retryable_incident()

        result = incident_service.update_retry_status(
            incident_id,
            incident_service.RetryVerificationUpdate(
                status="RETRY_UNVERIFIED",
                retry_result="UNKNOWN_QUEUE_STATE",
                execution_error="Queue item expired before correlation.",
            ),
        )

        self.assertEqual(result["status"], "RETRY_UNVERIFIED")
        self.assertIsNone(result["retry_build_number"])

    def test_retry_status_cannot_be_changed_from_pending(self):
        payload = self.make_payload()
        with patch.object(incident_service, "notify_slack", return_value=False):
            incident = incident_service.create_incident(payload)

        with self.assertRaises(HTTPException) as raised:
            incident_service.update_retry_status(
                incident["incident_id"],
                incident_service.RetryVerificationUpdate(
                    status="RETRY_SUCCEEDED",
                    retry_build_number=20,
                    retry_result="SUCCESS",
                ),
            )

        self.assertEqual(raised.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
