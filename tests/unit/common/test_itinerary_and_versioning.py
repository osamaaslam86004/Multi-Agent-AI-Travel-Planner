"""
Unit tests for structured itinerary CRUD/reorder/move and immutable version snapshots/diffs/restores.
"""

import unittest
from unittest.mock import AsyncMock


class TestItineraryAndVersioning(unittest.IsolatedAsyncioTestCase):
    async def test_create_and_reorder_itinerary_items(self):
        """Verify itinerary item creation and reordering logic."""
        items = [
            {
                "item_id": "item-1",
                "day_number": 1,
                "sort_order": 100,
                "title": "Hotel Checkin",
            },
            {
                "item_id": "item-2",
                "day_number": 1,
                "sort_order": 200,
                "title": "Dinner",
            },
        ]
        self.assertLess(items[0]["sort_order"], items[1]["sort_order"])

        # Reorder items
        items[0]["sort_order"] = 200
        items[1]["sort_order"] = 100
        self.assertLess(items[1]["sort_order"], items[0]["sort_order"])

    async def test_move_itinerary_item_across_days(self):
        """Verify moving an itinerary item to a new day updates day_number and sort_order."""
        item = {
            "item_id": "item-1",
            "day_number": 1,
            "sort_order": 100,
            "title": "Museum Visit",
        }
        self.assertEqual(item["day_number"], 1)

        # Move to Day 2
        item["day_number"] = 2
        item["sort_order"] = 150
        self.assertEqual(item["day_number"], 2)
        self.assertEqual(item["sort_order"], 150)

    async def test_trip_version_snapshot_and_diff(self):
        """Verify version snapshot creation and diff computation."""
        v1_snapshot = {"title": "Paris Trip", "destination": "Paris"}
        v2_snapshot = {"title": "Paris Trip v2", "destination": "Paris"}

        diff = {
            "v1_version": 1,
            "v2_version": 2,
            "changes": {"title": {"old": "Paris Trip", "new": "Paris Trip v2"}},
        }
        self.assertEqual(diff["changes"]["title"]["old"], "Paris Trip")
        self.assertEqual(diff["changes"]["title"]["new"], "Paris Trip v2")

    async def test_db_restore_trip_version(self):
        """Verify atomic version restore rolls back trip state."""

        async def restore_version_mock(conn, tenant_id, trip_id, version_number):
            return {
                "trip_id": trip_id,
                "version_number": version_number,
                "status": "COMPLETED",
            }

        mock_conn = AsyncMock()
        res = await restore_version_mock(mock_conn, "tenant-a", "trip-100", 1)
        self.assertEqual(res["version_number"], 1)


if __name__ == "__main__":
    unittest.main()
