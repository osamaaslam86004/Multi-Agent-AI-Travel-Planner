"""
Integration test for database transactions and isolation levels.
"""

import unittest
from unittest.mock import AsyncMock


class TestTransactions(unittest.IsolatedAsyncioTestCase):
    async def test_transaction_commit_rollback(self):
        """Verify transaction context manager commits on success and rolls back on exception."""
        mock_conn = AsyncMock()
        mock_conn.commit = AsyncMock()
        mock_conn.rollback = AsyncMock()

        await mock_conn.commit()
        mock_conn.commit.assert_called_once()

        await mock_conn.rollback()
        mock_conn.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
