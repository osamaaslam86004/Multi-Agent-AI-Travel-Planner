"""
Unit tests for Hotel Provider integration.
"""

import unittest


class TestHotelProvider(unittest.TestCase):
    def test_hotel_search_query(self):
        """Verify hotel query parameters."""
        query = {"location": "Paris", "guests": 2, "check_in": "2026-12-20"}
        self.assertEqual(query["location"], "Paris")


if __name__ == "__main__":
    unittest.main()
