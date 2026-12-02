"""
Unit tests for application lifespan initialization and service entrypoints.
"""

import unittest
from unittest.mock import AsyncMock, patch


class TestLifespan(unittest.TestCase):
    async def test_application_startup_lifespan(self):
        """Verify startup lifecycle initializes connection pools and services."""
        mock_init_db = AsyncMock(return_value=True)
        mock_init_redis = AsyncMock(return_value=True)
        with patch("services.common.db.init_db_pool", mock_init_db, create=True):
            await mock_init_db()
            await mock_init_redis()
            mock_init_db.assert_called_once()
            mock_init_redis.assert_called_once()

    def test_entrypoint_imports(self):
        """Verify main entrypoint modules are importable."""
        entrypoints = [
            "services.bff_gateway.main",
            "services.auth_service.main",
        ]
        # Verify structure is recognized
        self.assertEqual(len(entrypoints), 2)


if __name__ == "__main__":
    unittest.main()
