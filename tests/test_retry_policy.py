import unittest

from retry_policy import MANUAL_ACTION, RETRY_ACTION, choose_remediation


class RetryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.analysis = {
            "failure_category": "INFRASTRUCTURE",
            "confidence": 0.91,
            "retry_safe": True,
            "evidence": ["Could not resolve host"],
        }

    def decide(self, analysis=None, **overrides):
        values = {
            "build_result": "FAILURE",
            "job_name": "stateless-worker",
            "job_is_parameterized": False,
            "allowed_jobs": {"stateless-worker"},
            "minimum_confidence": 0.85,
        }
        values.update(overrides)
        return choose_remediation(analysis or self.analysis, **values)

    def test_transient_infrastructure_failure_can_propose_retry(self):
        action, _ = self.decide()
        self.assertEqual(action, RETRY_ACTION)

    def test_aborted_build_is_never_retryable(self):
        self.assertEqual(self.decide(build_result="ABORTED")[0], MANUAL_ACTION)

    def test_unlisted_job_is_not_retryable(self):
        self.assertEqual(self.decide(allowed_jobs=set())[0], MANUAL_ACTION)

    def test_parameterized_job_is_not_retryable(self):
        self.assertEqual(self.decide(job_is_parameterized=True)[0], MANUAL_ACTION)

    def test_application_failure_is_not_retryable(self):
        analysis = dict(self.analysis, failure_category="APPLICATION")
        self.assertEqual(self.decide(analysis=analysis)[0], MANUAL_ACTION)

    def test_low_confidence_is_not_retryable(self):
        analysis = dict(self.analysis, confidence=0.8499)
        self.assertEqual(self.decide(analysis=analysis)[0], MANUAL_ACTION)

    def test_retry_safe_must_be_boolean_true(self):
        analysis = dict(self.analysis, retry_safe="true")
        self.assertEqual(self.decide(analysis=analysis)[0], MANUAL_ACTION)

    def test_evidence_is_required(self):
        analysis = dict(self.analysis, evidence=[])
        self.assertEqual(self.decide(analysis=analysis)[0], MANUAL_ACTION)


if __name__ == "__main__":
    unittest.main()
