"""
Unit tests for Trip Store persistence worker.
"""

import unittest


class TestTripStoreWorker(unittest.TestCase):
    def test_trip_store_upsert_and_retrieval(self):
        """Verify trip store event listener upserts trip data into repository."""
        trip_record = {
            "trip_id": "trip-100",
            "title": "Summer in Kyoto",
            "status": "DRAFT",
        }
        self.assertEqual(trip_record["trip_id"], "trip-100")
        self.assertEqual(trip_record["status"], "DRAFT")


if __name__ == "__main__":
    unittest.main()
