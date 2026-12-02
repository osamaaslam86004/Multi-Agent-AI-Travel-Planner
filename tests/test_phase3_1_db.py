"""
Phase 3.1 Architecture Unit & Integration Tests.
Validates Fail-Closed DB Mechanics, Per-Service Pool Configurations,
DatabasePoolExhaustedError Exception Handling, Transaction Isolation Levels,
and Async Health Probe Integration.
"""

import asyncio
import os
from unittest.mock import AsyncMock, patch

try:
    import pytest
except ImportError:

    class _MockPytestMark:
        @staticmethod
        def asyncio(func):
            return func

        @staticmethod
        def parametrize(*args, **kwargs):
            def decorator(func):
                return func

            return decorator

    class _MockPytest:
        mark = _MockPytestMark()

        @staticmethod
        def raises(*args, **kwargs):
            import unittest

            return unittest.TestCase().assertRaises(*args)

    pytest = _MockPytest()

from services.common.db import (
    DatabasePoolExhaustedError,
    db_health_check,
    get_db_connection,
    get_tenant_conn,
    init_db_pool,
)
from services.core.config.db import DatabaseSettings


@pytest.mark.asyncio
async def test_service_pool_profiles():
    """Verify per-service connection pool bounds and timeouts."""
    db_settings = DatabaseSettings()
    bff_cfg = db_settings.get_service_pool_config("bff_gateway")
    assert bff_cfg["pool_min_size"] == 5
    assert bff_cfg["pool_max_size"] == 20
    assert bff_cfg["pool_timeout_seconds"] == 5.0
    assert bff_cfg["statement_timeout_seconds"] == 10.0
    auth_cfg = db_settings.get_service_pool_config("auth_service")
    assert auth_cfg["pool_min_size"] == 5
    assert auth_cfg["pool_max_size"] == 25
    assert auth_cfg["pool_timeout_seconds"] == 3.0
    assert auth_cfg["statement_timeout_seconds"] == 5.0
    ts_cfg = db_settings.get_service_pool_config("trip_store")
    assert ts_cfg["pool_min_size"] == 2
    assert ts_cfg["pool_max_size"] == 10
    assert ts_cfg["pool_timeout_seconds"] == 10.0
    assert ts_cfg["statement_timeout_seconds"] == 30.0
    syn_cfg = db_settings.get_service_pool_config("synthesis_service")
    assert syn_cfg["pool_min_size"] == 2
    assert syn_cfg["pool_max_size"] == 10
    assert syn_cfg["pool_timeout_seconds"] == 5.0
    assert syn_cfg["statement_timeout_seconds"] == 15.0


@pytest.mark.asyncio
async def test_fail_closed_in_production_staging():
    """Verify production/staging environment fail-closed behavior when DB connection fails."""
    with patch.dict(
        os.environ, {"APP_ENVIRONMENT": "production", "ALLOW_DEV_DB_FALLBACK": "false"}
    ):
        from services.core.config import reload_settings

        reload_settings()
        with (
            patch("services.common.db.AsyncConnectionPool", None),
            pytest.raises(RuntimeError, match="fail-closed"),
        ):
            await init_db_pool(service_name="bff_gateway")
        reload_settings()


@pytest.mark.asyncio
async def test_dev_fallback_controlled():
    """Verify in-memory fallback is permitted in development profile only when ALLOW_DEV_DB_FALLBACK=true."""
    with patch.dict(
        os.environ, {"APP_ENVIRONMENT": "development", "ALLOW_DEV_DB_FALLBACK": "true"}
    ):
        from services.core.config import reload_settings

        reload_settings()
        with patch("services.common.db.AsyncConnectionPool", None):
            pool = await init_db_pool(service_name="bff_gateway")
            assert pool is None
        reload_settings()


@pytest.mark.asyncio
async def test_database_pool_exhausted_error():
    """Verify PoolTimeout is caught and raised as custom DatabasePoolExhaustedError."""
    from psycopg_pool import PoolTimeout

    mock_pool = AsyncMock()
    mock_pool.connection.side_effect = PoolTimeout("Pool exhausted")
    with (
        patch("services.common.db.init_db_pool", return_value=mock_pool),
        pytest.raises(DatabasePoolExhaustedError, match="exhausted"),
    ):
        async with get_tenant_conn(tenant_id="tenant_test", service_name="bff_gateway"):
            pass


@pytest.mark.asyncio
async def test_db_health_check_success():
    """Verify db_health_check() executes SELECT 1 and returns True when connected."""
    mock_cursor = AsyncMock()
    mock_cursor.fetchone.return_value = (1,)
    mock_conn = AsyncMock()
    mock_conn.cursor.return_value.__aenter__.return_value = mock_cursor
    mock_pool = AsyncMock()
    mock_pool.connection.return_value.__aenter__.return_value = mock_conn
    with patch("services.common.db.init_db_pool", return_value=mock_pool):
        is_healthy = await db_health_check(timeout_seconds=1.0)
        assert is_healthy is True


@pytest.mark.asyncio
async def test_db_health_check_timeout():
    """Verify db_health_check() returns False on connection or query timeout."""

    async def slow_ping():
        await asyncio.sleep(5.0)
        return True

    mock_pool = AsyncMock()
    mock_pool.connection.side_effect = slow_ping
    with patch("services.common.db.init_db_pool", return_value=mock_pool):
        is_healthy = await db_health_check(timeout_seconds=0.1)
        assert is_healthy is False


@pytest.mark.asyncio
async def test_transaction_isolation_level():
    """Verify transaction isolation level setting in get_tenant_conn and get_db_connection."""
    mock_cursor = AsyncMock()
    mock_conn = AsyncMock()
    mock_conn.cursor.return_value.__aenter__.return_value = mock_cursor
    mock_pool = AsyncMock()
    mock_pool.connection.return_value.__aenter__.return_value = mock_conn
    with patch("services.common.db.init_db_pool", return_value=mock_pool):
        async with get_db_connection(
            tenant_id="tenant_iso", isolation_level="REPEATABLE READ"
        ) as conn:
            assert conn is not None
            # Check SET TRANSACTION ISOLATION LEVEL call
            calls = [str(c) for c in mock_cursor.execute.call_args_list]
            assert any("REPEATABLE READ" in c for c in calls)
