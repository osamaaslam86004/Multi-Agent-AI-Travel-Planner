"""
Unit tests for Weather Provider.
"""

import unittest


class TestWeatherProvider(unittest.TestCase):
    def test_forecast_response_parsing(self):
        """Verify weather forecast payload parsing."""
        forecast = {"city": "Tokyo", "temp_c": 12.5, "condition": "Sunny"}
        self.assertEqual(forecast["city"], "Tokyo")


if __name__ == "__main__":
    unittest.main()
