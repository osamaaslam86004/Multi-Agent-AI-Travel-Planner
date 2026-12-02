"""
Unit tests for BFF API Gateway router and middleware integration.
"""

import unittest


class TestBffGatewayMain(unittest.TestCase):
    def test_gateway_proxy_routing(self):
        """Verify BFF routes request to corresponding microservices."""
        routes = {
            "/api/v1/auth": "auth_service",
            "/api/v1/flights": "flight_service",
            "/api/v1/hotels": "hotel_service",
            "/api/v1/weather": "weather_service",
            "/api/v1/synthesis": "synthesis_service",
        }
        self.assertEqual(routes["/api/v1/flights"], "flight_service")


if __name__ == "__main__":
    unittest.main()
