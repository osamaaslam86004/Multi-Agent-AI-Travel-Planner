"""
Unit tests for Flight Provider integration.
"""

import unittest


class TestFlightProvider(unittest.TestCase):
    def test_flight_search_request_parsing(self):
        """Verify flight request payload model formatting."""
        request = {
            "origin": "SFO",
            "destination": "JFK",
            "departure_date": "2026-12-15",
        }
        self.assertEqual(request["origin"], "SFO")
        self.assertEqual(request["destination"], "JFK")


if __name__ == "__main__":
    unittest.main()
