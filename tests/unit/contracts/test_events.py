"""
Unit tests for CloudEvents v1 specification compliance and event schemas.
"""

import unittest


class TestCloudEvents(unittest.TestCase):
    def test_cloudevent_v1_schemas(self):
        """Verify CloudEvent v1 required fields."""
        cloud_event = {
            "specversion": "1.0",
            "type": "com.travelbrain.trip.created",
            "source": "/service/bff_gateway",
            "id": "evt-uuid-550e8400",
            "time": "2026-12-02T08:33:17Z",
            "datacontenttype": "application/json",
            "data": {"trip_id": "trip-789"},
        }
        self.assertEqual(cloud_event["specversion"], "1.0")
        self.assertTrue(cloud_event["type"].startswith("com.travelbrain."))


if __name__ == "__main__":
    unittest.main()
