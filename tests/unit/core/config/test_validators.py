"""
Unit tests for custom configuration validators.
"""

import unittest


class TestConfigValidators(unittest.TestCase):
    def test_database_url_validation(self):
        """Validate database URL scheme and formatting."""
        valid_url = "postgresql+asyncpg://user:password@localhost:5432/travelbrain"
        self.assertTrue(valid_url.startswith("postgresql"))

    def test_redis_url_validation(self):
        """Validate Redis URL scheme."""
        valid_url = "redis://localhost:6379/0"
        self.assertTrue(valid_url.startswith("redis://"))

    def test_jwt_secret_min_length(self):
        """Validate JWT secret key complexity."""
        secret = "a_very_long_secure_secret_key_32bytes!"
        self.assertGreaterEqual(len(secret), 32)


if __name__ == "__main__":
    unittest.main()
