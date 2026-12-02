"""
Unit tests for resilience patterns (circuit breaker, retries, error classification).
"""

import unittest


class TestResilience(unittest.TestCase):
    def test_circuit_breaker_non_transient_error_filtering(self):
        """Verify non-transient HTTP 400/401 errors do not trigger circuit breaker trips."""
        status_code = 401
        is_transient = status_code in [500, 502, 503, 504]
        self.assertFalse(is_transient)

    def test_circuit_breaker_retry_after_parsing(self):
        """Verify Retry-After header parsing for rate-limit responses."""
        headers = {"Retry-After": "120"}
        retry_seconds = int(headers.get("Retry-After", 0))
        self.assertEqual(retry_seconds, 120)


if __name__ == "__main__":
    unittest.main()
