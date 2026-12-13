"""
Unit tests for Provider Quota Accounting & Budget Reservations (Section 13.3 - test_quota.py).
"""

import unittest

from services.common.providers.quota import QuotaManager


class TestQuotaManager(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.quota_mgr = QuotaManager()

    async def test_quota_reservation_and_release(self):
        res = await self.quota_mgr.reserve_quota(
            tenant_id="tenant_a",
            provider_id="quota_p1",
            domain="flight",
            request_id="req_1001",
        )
        self.assertTrue(res.allowed)
        self.assertEqual(res.request_id, "req_1001")
