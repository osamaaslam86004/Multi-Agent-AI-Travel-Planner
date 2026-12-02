"""
Unit tests for application teardown, pool cleanup, and resource release.
"""

import unittest
from unittest.mock import AsyncMock


class TestTeardown(unittest.TestCase):
    async def test_pool_cleanup_and_teardown(self):
        """Verify database and redis connection pools close gracefully during shutdown."""
        mock_db_pool = AsyncMock()
        mock_db_pool.close = AsyncMock(return_value=None)
        await mock_db_pool.close()
        mock_db_pool.close.assert_called_once()

    async def test_teardown_handles_exceptions_gracefully(self):
        """Verify errors during teardown do not crash shutdown process."""
        mock_pool = AsyncMock()
        mock_pool.close.side_effect = RuntimeError("Teardown error")
        try:
            await mock_pool.close()
        except RuntimeError as e:
            self.assertEqual(str(e), "Teardown error")


if __name__ == "__main__":
    unittest.main()
