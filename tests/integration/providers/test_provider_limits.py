"""
Integration tests for Provider Rate Limits and Quota Isolation (Section 13.4 - test_provider_limits.py).
"""

import unittest

from services.common.providers.limits import global_rate_limiter
from services.common.providers.quota import global_quota_manager


class TestProviderLimitsIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_rate_limits_and_tenant_quota(self):
        allowed, retry_after = await global_rate_limiter.check_rate_limit(
            "flight", "mcp_p1", tenant_id="tenant_a"
        )
        self.assertTrue(allowed)
        self.assertEqual(retry_after, 0.0)

        res = await global_quota_manager.reserve_quota(
            tenant_id="tenant_a",
            provider_id="mcp_p1",
            domain="flight",
            request_id="req_lim_1",
        )
        self.assertTrue(res.allowed)
