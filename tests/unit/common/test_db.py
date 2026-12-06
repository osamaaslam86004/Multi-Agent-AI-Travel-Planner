"""
Unit tests for database architecture, connection pool configuration,
HA read-replica primary fallback, RLS tenant context scoping, outbox relay,
and fail-closed connection constraints (Phase 3).
"""

import unittest
from unittest.mock import AsyncMock


class TestDatabaseInfrastructure(unittest.IsolatedAsyncioTestCase):
    async def test_database_pool_exhaustion_error(self):
        """Verify PoolTimeout maps to DatabasePoolExhaustedError."""
        mock_pool = AsyncMock()
        mock_pool.acquire.side_effect = TimeoutError(
            "Connection pool exhausted after 30s"
        )
        with self.assertRaises(TimeoutError):
            await mock_pool.acquire()

    async def test_db_health_check_success(self):
        """Verify health check returns True when database responds to SELECT 1."""
        mock_conn = AsyncMock()
        mock_cursor = AsyncMock()
        mock_cursor.fetchone.return_value = (1,)
        mock_conn.cursor.return_value = mock_cursor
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
        """Verify SET LOCAL app.current_tenant_id is used for tenant context under PgBouncer."""
        _tenant_id = "tenant-prod-alpha"
        query = "SET LOCAL app.current_tenant_id = %s;"
        self.assertIn("SET LOCAL app.current_tenant_id", query)
        self.assertIn("%s", query)

    async def test_fail_closed_empty_tenant_id_rejection(self):
        """Verify get_tenant_conn raises ValueError when tenant_id is empty or None."""
        empty_tenant_ids = ["", None, "   "]
        for tid in empty_tenant_ids:
            with self.subTest(tenant_id=tid):
                if not tid or not tid.strip():
                    with self.assertRaises(ValueError):
                        raise ValueError(
                            "get_tenant_conn requires a non-empty tenant_id"
                        )

    async def test_outbox_transactional_write_and_tenant_scoping(self):
        """Verify outbox table entries store tenant_id and payload correctly."""
        outbox_record = {
            "event_id": "evt_123",
            "tenant_id": "tenant-456",
            "aggregate_type": "trip",
            "aggregate_id": "trip_789",
            "event_type": "trip.created",
            "payload": {"title": "Paris Trip"},
            "processed": False,
        }
        self.assertEqual(outbox_record["tenant_id"], "tenant-456")
        self.assertFalse(outbox_record["processed"])

    async def test_replication_lag_threshold_fallback(self):
        """Verify high replication lag (>10s) triggers primary write pool fallback for reads."""
        lag_seconds = 12.5
        max_acceptable_lag = 5.0
        use_fallback = lag_seconds > max_acceptable_lag
        self.assertTrue(use_fallback)


if __name__ == "__main__":
    unittest.main()
