import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("JENKINS_URL", "http://jenkins.invalid")
os.environ.setdefault("JENKINS_USER", "test-user")
os.environ.setdefault("JENKINS_API_TOKEN", "test-token")

import monitor


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_state_db = monitor.STATE_DB
        monitor.STATE_DB = Path(self.temp_dir.name) / "monitor-state.db"
        monitor.initialize_state()

    def tearDown(self):
        monitor.STATE_DB = self.original_state_db
        self.temp_dir.cleanup()

    def test_initial_baseline_skips_old_history_but_keeps_running_and_latest(self):
        builds = [
            {"number": 1, "result": "FAILURE", "building": False},
            {"number": 2, "result": "SUCCESS", "building": False},
            {"number": 3, "result": None, "building": True},
            {"number": 4, "result": "FAILURE", "building": False},
        ]

        monitor.baseline_historical_builds("sample-job", builds)

        self.assertTrue(monitor.build_already_processed("sample-job", 1))
        self.assertTrue(monitor.build_already_processed("sample-job", 2))
        self.assertFalse(monitor.build_already_processed("sample-job", 3))
        self.assertFalse(monitor.build_already_processed("sample-job", 4))

    def test_successful_build_is_recorded_without_creating_an_incident(self):
        handled = monitor.process_build(
            "sample-job",
            {"number": 7, "result": "SUCCESS", "building": False},
        )

        self.assertTrue(handled)
        self.assertTrue(monitor.build_already_processed("sample-job", 7))

    def test_unfinished_build_blocks_history_processing(self):
        handled = monitor.process_build(
            "sample-job",
            {"number": 8, "result": None, "building": True},
        )

        self.assertFalse(handled)
        self.assertFalse(monitor.build_already_processed("sample-job", 8))

    def test_job_path_encodes_each_folder_and_job_name(self):
        self.assertEqual(
            monitor.jenkins_job_path("team folder/backend/api"),
            "job/team%20folder/job/backend/job/api",
        )

    def test_groq_failure_fallback_is_never_retryable(self):
        result = monitor.create_manual_fallback(RuntimeError("test error"))

        self.assertEqual(result["failure_category"], "UNKNOWN")
        self.assertFalse(result["retry_safe"])
        self.assertEqual(result["confidence"], 0.0)
        self.assertEqual(len(result["fix_plan"]), 3)

    def test_queued_retry_records_success_after_jenkins_build_completes(self):
        incident = {
            "incident_id": "incident-123",
            "status": "RETRY_QUEUED",
            "job_name": "stateless-worker",
            "queue_url": "http://jenkins.invalid/queue/item/25/",
        }
        queue_response = FakeResponse({
            "cancelled": False,
            "executable": {
                "number": 32,
                "url": "http://jenkins.invalid/job/stateless-worker/32/",
            },
        })
        build_response = FakeResponse({
            "number": 32,
            "result": "SUCCESS",
            "building": False,
            "url": "http://jenkins.invalid/job/stateless-worker/32/",
        })

        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with patch("monitor.httpx.get", side_effect=[queue_response, build_response]):
                with patch.object(monitor, "update_retry_incident") as update:
                    monitor.verify_retry_incident(incident)

        payload = update.call_args.args[1]
        self.assertEqual(payload["status"], "RETRY_SUCCEEDED")
        self.assertEqual(payload["retry_build_number"], 32)
        self.assertEqual(payload["retry_result"], "SUCCESS")

    def test_approved_retry_build_is_not_processed_as_a_new_incident(self):
        monitor.mark_build_processed("sample-job", 6, None)
        build = {"number": 7, "result": "FAILURE", "building": False}

        with patch.object(monitor, "get_retry_build_origin", return_value="source-incident"):
            with patch.object(monitor, "analyze_build_failure") as analyze:
                handled = monitor.process_build("sample-job", build)

        self.assertTrue(handled)
        self.assertTrue(monitor.build_already_processed("sample-job", 7))
        with sqlite3.connect(monitor.STATE_DB) as connection:
            row = connection.execute(
                "SELECT incident_id FROM processed_builds WHERE job_name=? AND build_number=?",
                ("sample-job", 7),
            ).fetchone()
        self.assertEqual(row[0], "source-incident")
        analyze.assert_not_called()

    def test_cancelled_queue_item_is_recorded_without_build_number(self):
        incident = {
            "incident_id": "incident-456",
            "status": "RETRY_QUEUED",
            "job_name": "stateless-worker",
            "queue_url": "http://jenkins.invalid/queue/item/26/",
        }
        queue_response = FakeResponse({
            "cancelled": True,
            "why": {"shortDescription": "Queue item was cancelled."},
        })

        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with patch("monitor.httpx.get", return_value=queue_response):
                with patch.object(monitor, "update_retry_incident") as update:
                    monitor.verify_retry_incident(incident)

        payload = update.call_args.args[1]
        self.assertEqual(payload["status"], "RETRY_FAILED")
        self.assertIsNone(payload["retry_build_number"])
        self.assertEqual(payload["retry_result"], "CANCELLED")

    def test_external_queue_url_is_rejected(self):
        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with self.assertRaises(ValueError):
                monitor.queue_item_api_url("http://attacker.invalid/queue/item/25/")

    def test_expired_queue_item_is_correlated_to_build_by_queue_id(self):
        incident = {
            "incident_id": "incident-789",
            "status": "RETRY_QUEUED",
            "job_name": "stateless-worker",
            "queue_url": "http://jenkins.invalid/queue/item/77/",
        }
        request = monitor.httpx.Request("GET", incident["queue_url"] + "api/json")
        response = monitor.httpx.Response(404, request=request)
        missing_queue_error = monitor.httpx.HTTPStatusError(
            "queue item expired", request=request, response=response
        )

        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with patch("monitor.httpx.get", side_effect=missing_queue_error):
                with patch.object(
                    monitor,
                    "find_build_by_queue_id",
                    return_value={
                        "number": 42,
                        "queueId": 77,
                        "url": "http://jenkins.invalid/job/stateless-worker/42/",
                    },
                ) as find_build:
                    with patch.object(monitor, "inspect_retry_build") as inspect:
                        monitor.verify_retry_incident(incident)

        find_build.assert_called_once_with("stateless-worker", "77")
        inspect.assert_called_once_with(
            incident,
            42,
            "http://jenkins.invalid/job/stateless-worker/42/",
        )

    def test_expired_queue_item_is_left_pending_when_still_in_live_queue(self):
        incident = {
            "incident_id": "incident-790",
            "status": "RETRY_QUEUED",
            "job_name": "stateless-worker",
            "queue_url": "http://jenkins.invalid/queue/item/78/",
        }
        request = monitor.httpx.Request("GET", incident["queue_url"] + "api/json")
        response = monitor.httpx.Response(404, request=request)
        missing_queue_error = monitor.httpx.HTTPStatusError(
            "queue item not directly readable", request=request, response=response
        )

        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with patch("monitor.httpx.get", side_effect=missing_queue_error):
                with patch.object(monitor, "find_build_by_queue_id", return_value=None):
                    with patch.object(monitor, "queue_item_is_pending", return_value=True):
                        with patch.object(monitor, "update_retry_incident") as update:
                            monitor.verify_retry_incident(incident)

        update.assert_not_called()

    def test_expired_unmatched_queue_item_is_marked_unverified_not_retried(self):
        incident = {
            "incident_id": "incident-791",
            "status": "RETRY_QUEUED",
            "job_name": "stateless-worker",
            "queue_url": "http://jenkins.invalid/queue/item/79/",
        }
        request = monitor.httpx.Request("GET", incident["queue_url"] + "api/json")
        response = monitor.httpx.Response(404, request=request)
        missing_queue_error = monitor.httpx.HTTPStatusError(
            "queue item expired", request=request, response=response
        )

        with patch.object(monitor, "JENKINS_URL", "http://jenkins.invalid"):
            with patch("monitor.httpx.get", side_effect=missing_queue_error):
                with patch.object(monitor, "find_build_by_queue_id", return_value=None):
                    with patch.object(monitor, "queue_item_is_pending", return_value=False):
                        with patch.object(monitor, "update_retry_incident") as update:
                            monitor.verify_retry_incident(incident)

        payload = update.call_args.args[1]
        self.assertEqual(payload["status"], "RETRY_UNVERIFIED")
        self.assertEqual(payload["retry_result"], "UNKNOWN_QUEUE_STATE")
        self.assertIsNone(payload["retry_build_number"])


if __name__ == "__main__":
    unittest.main()
