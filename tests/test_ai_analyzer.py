import os
import unittest
from unittest.mock import patch

import ai_analyzer


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "choices": [
                {
                    "message": {
                        "content": (
                            '{"failure_category":"INFRASTRUCTURE",'
                            '"root_cause":"Temporary DNS resolution failure.",'
                            '"evidence":["Could not resolve host"],'
                            '"recommended_action":"Check DNS and retry after recovery.",'
                            '"fix_plan":["Confirm resolver reachability.","Check the agent DNS configuration."],'
                            '"confidence":0.91,"retry_safe":true}'
                        )
                    }
                }
            ]
        }


class AIAnalyzerTests(unittest.TestCase):
    def test_redacts_bearer_and_common_api_tokens(self):
        source = (
            "Authorization: Bearer abc.def.ghi "
            "GITHUB_TOKEN=ghp_123456789012345678901234567890 "
            "password=hunter2"
        )
        result = ai_analyzer.redact_secrets(source)
        self.assertNotIn("abc.def.ghi", result)
        self.assertNotIn("ghp_123456789012345678901234567890", result)
        self.assertNotIn("hunter2", result)
        self.assertIn("[REDACTED]", result)

    def test_truncates_from_the_beginning_and_keeps_log_tail(self):
        with patch.object(ai_analyzer, "MAX_LOG_CHARACTERS", 8):
            result = ai_analyzer.prepare_log_excerpt("0123456789ABC")
        self.assertEqual(result, "56789ABC")

    def test_extracts_json_from_markdown_fence(self):
        fence = chr(96) * 3
        result = ai_analyzer._extract_json_content(
            fence + 'json\n{"failure_category":"APPLICATION"}\n' + fence
        )
        self.assertEqual(result["failure_category"], "APPLICATION")

    def test_invalid_category_becomes_unknown_and_confidence_is_clamped(self):
        result = ai_analyzer.validate_analysis(
            {
                "failure_category": "MADE_UP",
                "root_cause": "Something failed.",
                "evidence": ["line one", "", "line two"],
                "recommended_action": "Inspect the log.",
                "confidence": 4.5,
                "retry_safe": "true",
            }
        )
        self.assertEqual(result["failure_category"], "UNKNOWN")
        self.assertEqual(result["confidence"], 1.0)
        self.assertEqual(result["evidence"], ["line one", "line two"])
        self.assertFalse(result["retry_safe"])

    def test_analyzer_posts_redacted_log_and_validates_response(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-only-key"}):
            with patch("ai_analyzer.httpx.post", return_value=FakeResponse()) as mocked_post:
                result = ai_analyzer.analyze_build_failure(
                    job_name="test-job",
                    build_number=12,
                    build_result="FAILURE",
                    console_log="Authorization: Bearer test-secret\nCould not resolve host",
                )
        request = mocked_post.call_args.kwargs
        sent_text = request["json"]["messages"][1]["content"]
        self.assertNotIn("test-secret", sent_text)
        self.assertEqual(request["json"]["model"], ai_analyzer.GROQ_MODEL)
        self.assertEqual(result["failure_category"], "INFRASTRUCTURE")
        self.assertTrue(result["retry_safe"])
        self.assertEqual(len(result["fix_plan"]), 2)
        self.assertAlmostEqual(result["confidence"], 0.91)


if __name__ == "__main__":
    unittest.main()
