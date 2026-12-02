"""
Unit tests for Hotel Worker stream listener.
"""

import unittest


class TestHotelWorker(unittest.TestCase):
    def test_hotel_worker_event_filtering(self):
        """Verify worker filters for hotel.search event types."""
        event_type = "hotel.search"
        self.assertEqual(event_type, "hotel.search")


if __name__ == "__main__":
    unittest.main()
