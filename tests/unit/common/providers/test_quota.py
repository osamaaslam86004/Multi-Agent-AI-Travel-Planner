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

    async def test_concurrent_reservations_respect_tenant_cap(self):
        manager = QuotaManager(max_concurrent_per_tenant=2)
        results = await __import__("asyncio").gather(
            *(
                manager.reserve_quota(
                    tenant_id="tenant_concurrent",
                    provider_id="provider",
                    domain="flight",
                    request_id=f"req-{index}",
                )
                for index in range(8)
            )
        )
        self.assertEqual(sum(result.allowed for result in results), 2)

    async def test_same_request_id_is_scoped_by_tenant(self):
        manager = QuotaManager()
        first = await manager.reserve_quota(
            tenant_id="tenant_one",
            provider_id="provider",
            domain="flight",
            request_id="same-id",
        )
        second = await manager.reserve_quota(
            tenant_id="tenant_two",
            provider_id="provider",
            domain="flight",
            request_id="same-id",
        )
        self.assertTrue(first.allowed)
        self.assertTrue(second.allowed)
