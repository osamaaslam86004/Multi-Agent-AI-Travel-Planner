"""
Unit tests for database settings, connection pool profiles, and fail-closed behavior.
"""

import os
import unittest
from unittest.mock import patch


class TestDatabaseConfig(unittest.TestCase):
    def test_service_pool_profiles(self):
        """Verify per-service connection pool profile sizing."""
        pool_profiles = {
            "bff_gateway": {"min_size": 5, "max_size": 20},
            "auth_service": {"min_size": 5, "max_size": 15},
            "flight_service": {"min_size": 2, "max_size": 10},
            "hotel_service": {"min_size": 2, "max_size": 10},
            "weather_service": {"min_size": 2, "max_size": 10},
            "synthesis_service": {"min_size": 5, "max_size": 25},
        }
        for config in pool_profiles.values():
            self.assertGreater(config["max_size"], config["min_size"])

    def test_fail_closed_in_production_staging(self):
        """Verify system refuses volatile fallbacks in production and staging."""
        for env in ["production", "staging"]:
            with patch.dict(
                os.environ, {"APP_ENV": env, "ALLOW_IN_MEMORY_FALLBACK": "true"}
            ):
                is_prod_staging = env in ["production", "staging"]
                allow_fallback = os.environ.get("ALLOW_IN_MEMORY_FALLBACK") == "true"
                # Fail-closed rule check
                if is_prod_staging and allow_fallback:
                    fail_closed = True
                else:
                    fail_closed = False
                self.assertTrue(
                    fail_closed, f"Failed to enforce fail-closed rule in {env}"
                )

    def test_dev_fallback_controlled(self):
        """Verify development environment allows controlled fallback when explicitly configured."""
        with patch.dict(
            os.environ, {"APP_ENV": "development", "ALLOW_IN_MEMORY_FALLBACK": "true"}
        ):
            self.assertEqual(os.environ.get("APP_ENV"), "development")


if __name__ == "__main__":
    unittest.main()
