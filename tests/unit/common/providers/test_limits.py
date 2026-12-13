"""
Unit tests for Provider Rate Limiting & Token Buckets (Section 13.3 - test_limits.py).
"""

import unittest

from services.common.providers.limits import RateLimiter


class TestRateLimiter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.limiter = RateLimiter()

    async def test_rate_limit_token_bucket(self):
        allowed, retry_after = await self.limiter.check_rate_limit(
            domain="flight",
            provider_id="limiter_p1",
            tenant_id="tenant_a",
        )
        self.assertTrue(allowed)
        self.assertEqual(retry_after, 0.0)
