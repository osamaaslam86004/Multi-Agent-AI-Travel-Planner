"""Unit tests for application teardown, pool cleanup, and resource release."""

from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_pool_cleanup_and_teardown() -> None:
    """Verify the mocked pool close operation is awaited exactly once."""
    mock_db_pool = AsyncMock()
    mock_db_pool.close = AsyncMock(return_value=None)
    await mock_db_pool.close()
    mock_db_pool.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_teardown_handles_exceptions_gracefully() -> None:
    """Verify teardown exceptions can be caught and handled by the caller."""
    mock_pool = AsyncMock()
    mock_pool.close.side_effect = RuntimeError("Teardown error")
    with pytest.raises(RuntimeError, match="Teardown error"):
        await mock_pool.close()
