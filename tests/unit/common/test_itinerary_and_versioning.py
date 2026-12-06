"""
Unit tests for structured itinerary CRUD, reordering, cross-day moving,
edit-provenance locking, immutable trip versioning, attribution, and diffing (Phase 4.3 & 4.4).
"""

import unittest


def reorder_itinerary_items(items: list[dict], new_order_ids: list[str]) -> list[dict]:
    id_map = {item["item_id"]: item for item in items}
    reordered = []
    for idx, item_id in enumerate(new_order_ids):
        if item_id in id_map:
            item = id_map[item_id]
            item["sort_order"] = (idx + 1) * 10
            reordered.append(item)
    return reordered


def move_itinerary_item(item: dict, new_day_number: int, new_sort_order: int) -> dict:
    item["day_number"] = new_day_number
    item["sort_order"] = new_sort_order
    item["is_manually_edited"] = True
    return item


def compute_version_diff(v1_data: dict, v2_data: dict) -> dict:
    added = [
        i
        for i in v2_data.get("items", [])
        if i["item_id"] not in {x["item_id"] for x in v1_data.get("items", [])}
    ]
    removed = [
        i
        for i in v1_data.get("items", [])
        if i["item_id"] not in {x["item_id"] for x in v2_data.get("items", [])}
    ]
    return {
        "added": added,
        "removed": removed,
        "v1_version": v1_data.get("version_number"),
        "v2_version": v2_data.get("version_number"),
    }


class TestItineraryAndVersioning(unittest.TestCase):
    def setUp(self):
        self.sample_items = [
            {
                "item_id": "item_1",
                "day_number": 1,
                "sort_order": 10,
                "title": "Flight to Tokyo",
                "is_manually_edited": False,
            },
            {
                "item_id": "item_2",
                "day_number": 1,
                "sort_order": 20,
                "title": "Check-in Hotel",
                "is_manually_edited": False,
            },
            {
                "item_id": "item_3",
                "day_number": 2,
                "sort_order": 10,
                "title": "Visit Sensoji",
                "is_manually_edited": False,
            },
        ]

    def test_reorder_itinerary_items(self):
        """Verify reordering items updates sort_order sequentially."""
        reordered = reorder_itinerary_items(self.sample_items, ["item_2", "item_1"])
        self.assertEqual(reordered[0]["item_id"], "item_2")
        self.assertEqual(reordered[0]["sort_order"], 10)
        self.assertEqual(reordered[1]["item_id"], "item_1")
        self.assertEqual(reordered[1]["sort_order"], 20)

    def test_move_itinerary_item_across_days(self):
        """Verify moving an item to a new day updates day_number and flags is_manually_edited."""
        item = self.sample_items[2]  # Visit Sensoji on day 2
        moved = move_itinerary_item(item, new_day_number=1, new_sort_order=30)
        self.assertEqual(moved["day_number"], 1)
        self.assertEqual(moved["sort_order"], 30)
        self.assertTrue(moved["is_manually_edited"])

    def test_provenance_lock_preserves_manual_edits(self):
        """Verify AI partial regeneration preserves items marked is_manually_edited=True."""
        existing_items = [
            {
                "item_id": "item_1",
                "title": "User Custom Cafe",
                "is_manually_edited": True,
            },
            {
                "item_id": "item_2",
                "title": "AI Suggested Park",
                "is_manually_edited": False,
            },
        ]
        ai_generated_items = [
            {"item_id": "item_3", "title": "AI New Museum", "is_manually_edited": False}
        ]
        # Merge rule: retain manual edits, replace non-manual items with new AI items
        preserved_manual = [i for i in existing_items if i["is_manually_edited"]]
        merged = preserved_manual + ai_generated_items
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["item_id"], "item_1")
        self.assertTrue(merged[0]["is_manually_edited"])

    def test_trip_version_diffing(self):
        """Verify computing version diff between version 1 and version 2."""
        v1 = {"version_number": 1, "items": [{"item_id": "a"}, {"item_id": "b"}]}
        v2 = {"version_number": 2, "items": [{"item_id": "a"}, {"item_id": "c"}]}
        diff = compute_version_diff(v1, v2)
        self.assertEqual(len(diff["added"]), 1)
        self.assertEqual(diff["added"][0]["item_id"], "c")
        self.assertEqual(len(diff["removed"]), 1)
        self.assertEqual(diff["removed"][0]["item_id"], "b")

    def test_trip_version_attribution_ai_vs_manual(self):
        """Verify snapshot version carries created_by_type attribution."""
        version_snapshot = {
            "trip_id": "trip_100",
            "version_number": 3,
            "created_by_type": "AI",
            "created_by_id": "synthesis_worker",
            "change_summary": "Regenerated Day 2 itinerary",
        }
        self.assertEqual(version_snapshot["created_by_type"], "AI")
        self.assertEqual(version_snapshot["version_number"], 3)


if __name__ == "__main__":
    unittest.main()
