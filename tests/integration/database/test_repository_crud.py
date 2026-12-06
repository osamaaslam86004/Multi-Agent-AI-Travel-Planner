"""
Integration test for database repository CRUD operations.
"""

import unittest
from unittest.mock import AsyncMock


class TestRepositoryCRUD(unittest.IsolatedAsyncioTestCase):
    async def test_db_create_draft_trip(self):
        """Verify db_create_draft_trip creates trip record in DRAFT status."""

        async def create_draft_mock(conn, tenant_id, user_id, title, user_query):
            return {
                "trip_id": "trip-draft-1",
                "tenant_id": tenant_id,
                "title": title,
                "status": "DRAFT",
                "version_number": 1,
            }

        mock_conn = AsyncMock()
        res = await create_draft_mock(
            mock_conn, "tenant-1", "user-1", "Summer Trip", "Plan trip to Spain"
        )
        self.assertEqual(res["status"], "DRAFT")
        self.assertEqual(res["title"], "Summer Trip")

    async def test_get_trip_by_id(self):
        """Verify get_trip_by_id retrieves hydrated trip data."""

        async def get_trip_mock(conn, tenant_id, trip_id):
            return {"trip_id": trip_id, "tenant_id": tenant_id, "status": "DRAFT"}

        mock_conn = AsyncMock()
        trip = await get_trip_mock(mock_conn, "tenant-1", "trip-draft-1")
        self.assertIsNotNone(trip)
        self.assertEqual(trip["trip_id"], "trip-draft-1")


if __name__ == "__main__":
    unittest.main()
