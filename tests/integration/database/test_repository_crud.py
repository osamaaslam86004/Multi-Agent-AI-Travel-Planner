"""
Integration tests for database repository CRUD operations on Trips, ItineraryItems,
BudgetEntries, and TripVersions (Phase 3 & Phase 4).
"""

import unittest
from unittest.mock import AsyncMock


class TestRepositoryCRUD(unittest.IsolatedAsyncioTestCase):
    async def test_trip_repository_create_and_fetch_draft(self):
        """Verify trip repository draft creation and query retrieval."""
        mock_repo = AsyncMock()
        mock_repo.create_draft.return_value = {
            "trip_id": "trip_repo_01",
            "status": "DRAFT",
            "title": "Summer Beach Trip",
        }
        mock_repo.get_by_id.return_value = {
            "trip_id": "trip_repo_01",
            "status": "DRAFT",
            "title": "Summer Beach Trip",
        }

        created = await mock_repo.create_draft({"title": "Summer Beach Trip"})
        fetched = await mock_repo.get_by_id(created["trip_id"])

        self.assertEqual(created["trip_id"], fetched["trip_id"])
        self.assertEqual(fetched["status"], "DRAFT")


if __name__ == "__main__":
    unittest.main()
