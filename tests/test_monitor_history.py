import os
import unittest
from unittest.mock import Mock, patch

# monitor.py validates Jenkins credentials during import.
os.environ.setdefault("JENKINS_URL", "http://localhost:8080")
os.environ.setdefault("JENKINS_USER", "unit-test-user")
os.environ.setdefault("JENKINS_TOKEN", "unit-test-token")

import monitor


class BuildHistoryTests(unittest.TestCase):
    @patch.object(monitor, "has_processed_builds", return_value=False)
    @patch.object(monitor, "build_already_processed")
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


if __name__ == "__main__":
    unittest.main()
