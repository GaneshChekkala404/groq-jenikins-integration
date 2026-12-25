import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

# monitor.py validates Jenkins credentials during import.
os.environ.setdefault("JENKINS_URL", "http://localhost:8080")
os.environ.setdefault("JENKINS_USER", "unit-test-user")
os.environ.setdefault("JENKINS_TOKEN", "unit-test-token")

import monitor


class BuildHistoryTests(unittest.TestCase):
    @patch.object(monitor, "has_processed_builds", return_value=False)
    @patch.object(monitor, "build_already_processed", return_value=False)
    @patch.object(monitor, "jenkins_get")
    def test_first_scan_reads_only_latest_page_and_returns_oldest_first(
        self, mock_get, _mock_processed, _mock_has_state
    ):
        mock_get.return_value = Mock(
            json=lambda: {
                "builds": [
                    {"number": 12, "result": "SUCCESS", "building": False},
                    {"number": 11, "result": "FAILURE", "building": False},
                ]
            }
        )

        builds = monitor.get_build_history("job/example", "example", page_size=2)

        self.assertEqual([item["number"] for item in builds], [11, 12])
        self.assertEqual(mock_get.call_count, 1)

    @patch.object(monitor, "has_processed_builds", return_value=True)
    @patch.object(monitor, "build_already_processed")
    @patch.object(monitor, "jenkins_get")
    def test_incremental_scan_pages_until_a_fully_processed_page(
        self, mock_get, mock_processed, _mock_has_state
    ):
        mock_get.side_effect = [
            Mock(json=lambda: {
                "builds": [
                    {"number": 4, "result": "SUCCESS", "building": False},
                    {"number": 3, "result": "FAILURE", "building": False},
                ]
            }),
            Mock(json=lambda: {
                "builds": [
                    {"number": 2, "result": "SUCCESS", "building": False},
                    {"number": 1, "result": "SUCCESS", "building": False},
                ]
            }),
        ]
        mock_processed.side_effect = lambda _job, number: number <= 2

        builds = monitor.get_build_history("job/example", "example", page_size=2)

        self.assertEqual([item["number"] for item in builds], [1, 2, 3, 4])
        self.assertEqual(mock_get.call_count, 2)


class ProcessBuildSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = monitor.STATE_DB
        monitor.STATE_DB = Path(self.temp_dir.name) / "monitor-test.db"
        monitor.initialize_state()

    def tearDown(self):
        monitor.STATE_DB = self.original_db
        self.temp_dir.cleanup()

    def test_running_build_is_not_marked_processed(self):
        handled = monitor.process_build(
            "example", {"number": 7, "result": None, "building": True}
        )
        self.assertFalse(handled)
        self.assertFalse(monitor.build_already_processed("example", 7))

    @patch.object(monitor, "MONITOR_JOBS", {"example"})
    @patch.object(monitor, "get_build_history", return_value=[
        {"number": 7, "result": None, "building": True},
        {"number": 8, "result": "SUCCESS", "building": False},
    ])
    @patch.object(monitor, "process_build", side_effect=[False, True])
    def test_poll_stops_at_first_incomplete_build(
        self, mock_process, _mock_history
    ):
        monitor.poll_once()
        self.assertEqual(mock_process.call_count, 1)
        self.assertEqual(mock_process.call_args.args[1]["number"], 7)

    def test_successful_build_is_recorded_without_incident(self):
        with patch.object(monitor, "httpx") as mock_http:
            handled = monitor.process_build(
                "example", {"number": 8, "result": "SUCCESS", "building": False}
            )
        self.assertTrue(handled)
        self.assertTrue(monitor.build_already_processed("example", 8))
        mock_http.post.assert_not_called()

    @patch.object(monitor, "get_job_parameterization", return_value=False)
    @patch.object(monitor, "jenkins_get", return_value=Mock(text="build failed"))
    @patch.object(monitor, "analyze_build_failure", return_value={
        "failure_category": "APPLICATION",
        "root_cause": "Application test failed",
        "evidence": ["test assertion failed"],
        "recommended_action": "Review the failing test",
        "confidence": 0.95,
        "retry_safe": False,
    })
    @patch.object(monitor, "choose_remediation", return_value=("MANUAL_REVIEW", "Not retryable"))
    @patch.object(monitor.httpx, "post")
    def test_incident_api_failure_leaves_build_unprocessed_for_next_poll(
        self, mock_post, _mock_policy, _mock_analyzer, _mock_jenkins, _mock_parameterized
    ):
        mock_post.side_effect = RuntimeError("incident API unavailable")
        handled = monitor.process_build(
            "example", {"number": 9, "result": "FAILURE", "building": False}
        )
        self.assertFalse(handled)
        self.assertFalse(monitor.build_already_processed("example", 9))

    @patch.object(monitor, "get_retry_build_origin", return_value=None)
    @patch.object(monitor, "get_job_parameterization", return_value=False)
    @patch.object(monitor, "jenkins_get", return_value=Mock(text="build failed"))
    @patch.object(monitor, "analyze_build_failure", return_value={
        "failure_category": "APPLICATION",
        "root_cause": "Application test failed",
        "evidence": ["test assertion failed"],
        "recommended_action": "Review the failing test",
        "confidence": 0.95,
        "retry_safe": False,
    })
    @patch.object(monitor, "choose_remediation", return_value=("MANUAL_REVIEW", "Not retryable"))
    @patch.object(monitor.httpx, "post")
    def test_duplicate_incident_response_is_still_recorded(
        self, mock_post, _mock_policy, _mock_analyzer, _mock_jenkins, _mock_parameterized, _mock_retry_origin
    ):
        mock_post.return_value = Mock(
            raise_for_status=lambda: None,
            json=lambda: {"incident_id": "existing-id", "created": False},
        )
        handled = monitor.process_build(
            "example", {"number": 10, "result": "FAILURE", "building": False}
        )
        self.assertTrue(handled)
        self.assertTrue(monitor.build_already_processed("example", 10))
        self.assertEqual(mock_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
