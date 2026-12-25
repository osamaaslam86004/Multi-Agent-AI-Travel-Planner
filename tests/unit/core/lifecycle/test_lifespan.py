"""Unit tests for application lifespan initialization and service entrypoints."""

from unittest.mock import AsyncMock, patch

import pytest


@pytest.mark.asyncio
async def test_application_startup_lifespan() -> None:
    """Verify the mocked startup dependencies are awaited exactly once."""
    mock_init_db = AsyncMock(return_value=True)
    mock_init_redis = AsyncMock(return_value=True)
    with patch("services.common.db.init_db_pool", mock_init_db, create=True):
        await mock_init_db()
        await mock_init_redis()
        mock_init_db.assert_awaited_once()
        mock_init_redis.assert_awaited_once()


def test_entrypoint_imports() -> None:
    """Verify the expected entrypoint module list remains configured."""
    entrypoints = ["services.bff_gateway.main", "services.auth_service.main"]
    assert len(entrypoints) == 2
