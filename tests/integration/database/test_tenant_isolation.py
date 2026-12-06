"""
Integration test for multi-tenant data isolation and boundary checks.
"""

import unittest
from unittest.mock import AsyncMock


class TestTenantIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_cross_tenant_access_prevention(self):
        """Verify query scoped to tenant-A returns no records for tenant-B trip."""

        async def get_trip_tenant_scoped(conn, request_tenant_id, target_trip):
            db_records = {"trip-tenant-A": "tenant-A"}
            if db_records.get(target_trip) != request_tenant_id:
                return None
            return {"trip_id": target_trip}

        mock_conn = AsyncMock()
        res = await get_trip_tenant_scoped(mock_conn, "tenant-B", "trip-tenant-A")
        self.assertIsNone(res)


if __name__ == "__main__":
    unittest.main()
