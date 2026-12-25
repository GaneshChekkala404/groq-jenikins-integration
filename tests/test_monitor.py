import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("JENKINS_URL", "http://jenkins.invalid")
os.environ.setdefault("JENKINS_USER", "test-user")
os.environ.setdefault("JENKINS_API_TOKEN", "test-token")

import monitor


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


if __name__ == "__main__":
    unittest.main()
