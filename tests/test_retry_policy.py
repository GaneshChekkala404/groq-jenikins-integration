import unittest

from retry_policy import choose_remediation


BASE_ANALYSIS = {
    "failure_category": "INFRASTRUCTURE",
    "confidence": 0.92,
    "retry_safe": True,
    "evidence": ["Jenkins agent connection reset while downloading an artifact."],
}


class RetryPolicyTests(unittest.TestCase):
    def test_allows_only_eligible_infrastructure_retry(self):
        action, _ = choose_remediation(
            BASE_ANALYSIS,
            build_result="FAILURE",
            job_name="deploy-service",
            job_is_parameterized=False,
            allowed_jobs={"deploy-service"},
        )
        self.assertEqual(action, "RETRY_BUILD")

    def test_rejects_parameterized_job(self):
        action, _ = choose_remediation(
            BASE_ANALYSIS,
            build_result="FAILURE",
            job_name="deploy-service",
            job_is_parameterized=True,
            allowed_jobs={"deploy-service"},
        )
        self.assertEqual(action, "MANUAL_REVIEW")

    def test_rejects_job_not_in_allowlist(self):
        action, _ = choose_remediation(
            BASE_ANALYSIS,
            build_result="FAILURE",
            job_name="unapproved-job",
            job_is_parameterized=False,
            allowed_jobs={"deploy-service"},
        )
        self.assertEqual(action, "MANUAL_REVIEW")

    def test_rejects_aborted_build(self):
        action, _ = choose_remediation(
            BASE_ANALYSIS,
            build_result="ABORTED",
            job_name="deploy-service",
            job_is_parameterized=False,
            allowed_jobs={"deploy-service"},
        )
        self.assertEqual(action, "MANUAL_REVIEW")


if __name__ == "__main__":
    unittest.main()
