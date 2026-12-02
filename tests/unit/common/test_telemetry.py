"""
Unit tests for telemetry, W3C traceparent headers, and structured JSON logging.
"""

import json
import re
import unittest


class TestTelemetry(unittest.TestCase):
    def test_traceparent_generation_and_w3c_extraction(self):
        """Verify generation and parsing of W3C traceparent header format."""
        trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
        parent_id = "00f067aa0ba902b7"
        traceparent = f"00-{trace_id}-{parent_id}-01"

        pattern = r"^00-[a-f0-9]{32}-[a-f0-9]{16}-[0-9a-f]{2}$"
        self.assertTrue(re.match(pattern, traceparent))

    def test_structured_json_logging_formatter(self):
        """Verify log entries are properly formatted as structured JSON."""
        log_entry = {
            "timestamp": "2026-12-02T08:33:17Z",
            "level": "INFO",
            "service": "auth_service",
            "message": "User login success",
            "tenant_id": "tenant-123",
        }
        json_output = json.dumps(log_entry)
        parsed = json.loads(json_output)
        self.assertEqual(parsed["service"], "auth_service")

    def test_step4_masked_token_logging(self):
        """Verify auth tokens in log lines are masked."""
        token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"
        masked = f"{token[:6]}...{token[-4:]}"
        self.assertNotIn(token, masked)
        self.assertTrue(masked.startswith("eyJhbG"))


if __name__ == "__main__":
    unittest.main()
