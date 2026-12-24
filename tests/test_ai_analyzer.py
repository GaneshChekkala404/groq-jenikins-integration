import unittest

from ai_analyzer import prepare_log_excerpt, validate_analysis


class AIAnalyzerTests(unittest.TestCase):
    def test_redacts_common_secrets(self):
        log = "Authorization: Bearer abc.def.ghi\npassword=hunter2"
        result = prepare_log_excerpt(log)
        self.assertNotIn("abc.def.ghi", result)
        self.assertNotIn("hunter2", result)
        self.assertIn("[REDACTED]", result)

    def test_bounds_log_excerpt(self):
        result = prepare_log_excerpt("x" * 20000)
        self.assertEqual(len(result), 18000)

    def test_normalizes_untrusted_model_output(self):
        result = validate_analysis({
            "failure_category": "made-up-category",
            "root_cause": "  Cause  ",
            "evidence": [" line one ", "", "line two"],
            "recommended_action": " Inspect the first error ",
            "confidence": 1.5,
            "retry_safe": "true",
        })
        self.assertEqual(result["failure_category"], "UNKNOWN")
        self.assertEqual(result["root_cause"], "Cause")
        self.assertEqual(result["evidence"], ["line one", "line two"])
        self.assertEqual(result["confidence"], 1.0)
        self.assertFalse(result["retry_safe"])


if __name__ == "__main__":
    unittest.main()
