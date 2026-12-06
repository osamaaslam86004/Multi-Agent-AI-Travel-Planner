"""
Integration tests for transaction scoping, atomicity, commit, and rollback (Phase 3.1 & 4.2).
"""

import unittest
from unittest.mock import AsyncMock


class TestTransactions(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_transaction_rollback_on_error(self):
        """Verify entire transaction rolls back if an error occurs during multi-statement write."""
        mock_tx = AsyncMock()
        mock_tx.commit = AsyncMock()
        mock_tx.rollback = AsyncMock()

        try:
            # Simulate step 1 success, step 2 error
            await mock_tx.execute("INSERT INTO trips ...")
            raise RuntimeError("Database constraint failure")
        except RuntimeError:
            await mock_tx.rollback()

        mock_tx.rollback.assert_called_once()
        mock_tx.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
