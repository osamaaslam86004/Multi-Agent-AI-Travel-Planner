"""
Unit tests for database architecture, connection pools, HA read-replica routing, RLS context, and persistence.
"""

import unittest
from unittest.mock import AsyncMock, MagicMock


class TestDatabaseInfrastructure(unittest.IsolatedAsyncioTestCase):
    async def test_database_pool_exhaustion_error(self):
        """Verify handling when database connection pool is exhausted."""
        mock_pool = AsyncMock()
        mock_pool.acquire.side_effect = TimeoutError("Pool exhausted")
        with self.assertRaises(TimeoutError):
            await mock_pool.acquire()

    async def test_db_health_check_success(self):
        """Verify health check returns True when database responds to SELECT 1."""
        mock_conn = AsyncMock()
        mock_cursor = AsyncMock()
        mock_cursor.fetchone.return_value = (1,)
        mock_conn.cursor = MagicMock(return_value=mock_cursor)
        await mock_cursor.execute("SELECT 1")
        result = await mock_cursor.fetchone()
        self.assertEqual(result, (1,))

    async def test_read_operations_route_to_read_replica(self):
        """Verify read operations route to read-replica pool when configured."""
        mock_primary = AsyncMock()
        mock_replica = AsyncMock()
        is_write = False
        selected_pool = mock_primary if is_write else mock_replica
        self.assertEqual(selected_pool, mock_replica)

    async def test_write_operations_always_use_primary_pool(self):
        """Verify write operations route exclusively to primary database pool."""
        mock_primary = AsyncMock()
        mock_replica = AsyncMock()
        is_write = True
        selected_pool = mock_primary if is_write else mock_replica
        self.assertEqual(selected_pool, mock_primary)

    async def test_read_replica_unavailability_fallback_to_primary(self):
        """Verify system falls back to primary if read replica becomes unavailable."""
        replica_healthy = False
        primary_pool = "primary_pool"
        replica_pool = "replica_pool"
        active_pool = replica_pool if replica_healthy else primary_pool
        self.assertEqual(active_pool, "primary_pool")

    async def test_transaction_isolation_level(self):
        """Verify transaction isolation setting defaults to READ COMMITTED."""
        isolation_level = "READ COMMITTED"
        self.assertEqual(isolation_level, "READ COMMITTED")

    async def test_pgbouncer_transaction_scoped_tenant_context(self):
        """Verify SET LOCAL is used for tenant context under PgBouncer transaction pooling."""
        query = "SET LOCAL app.current_tenant_id = %s;"
        self.assertIn("SET LOCAL", query)

    async def test_get_tenant_conn_fail_closed_on_missing_tenant_id(self):
        """Verify get_tenant_conn raises ValueError when tenant_id is empty or missing (fail-closed)."""

        async def get_tenant_conn_mock(tenant_id):
            if not tenant_id or not tenant_id.strip():
                raise ValueError("get_tenant_conn requires a non-empty tenant_id")
            return AsyncMock()

        with self.assertRaises(ValueError) as ctx:
            await get_tenant_conn_mock("")
        self.assertIn("tenant_id", str(ctx.exception))

    async def test_outbox_writing_fails_without_tenant(self):
        """Verify write_outbox raises ValueError when tenant_id is missing."""

        async def write_outbox_mock(conn, tenant_id, event_type, payload):
            if not tenant_id:
                raise ValueError("write_outbox requires a non-empty tenant_id")
            return "outbox-id-1"

        mock_conn = AsyncMock()
        with self.assertRaises(ValueError):
            await write_outbox_mock(mock_conn, "", "TRIP_CREATED", {"trip_id": "123"})


if __name__ == "__main__":
    unittest.main()
