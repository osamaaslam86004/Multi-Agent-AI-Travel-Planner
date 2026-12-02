import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("APP_ENVIRONMENT", "development")
os.environ.setdefault("ALLOW_DEV_DB_FALLBACK", "true")
"""
Comprehensive Unit & Integration Test Suite for Phase 3.6 HA Database Operations.
Validates Primary & Read-Replica Pool Initialization, Dual-Pool Routing, Replica Fallback,
Fail-Closed Behavior, DatabasePoolExhaustedError Handling, Tenant Context RLS Propagation,
PgBouncer Compatibility, Pydantic DatabaseSettings HA Attributes, WAL Archiving / PITR Tooling,
and Alembic Migration 007 Performance Indexing.
"""
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from services.common.db import (
    DatabasePoolExhaustedError,
    close_db_pool,
    get_db_connection,
    get_tenant_conn,
    init_db_pool,
)
from services.core.config.db import DatabaseSettings
from services.shared.exceptions import ServiceUnavailableError
from tools.postgres_pitr_backup import (
    print_restore_instructions,
    prune_old_backups_and_wal,
)


def build_mock_pool():
    mock_pool = MagicMock()
    mock_pool.open = AsyncMock()
    mock_pool.close = AsyncMock()
    mock_pool.min_size = 2
    mock_pool.max_size = 10
    mock_pool.get_stats.return_value = {"requests_waiting": 0}
    mock_conn_cm = AsyncMock()
    mock_conn = MagicMock()
    mock_conn.execute = AsyncMock()
    mock_conn.commit = AsyncMock()
    mock_conn.transaction.return_value = AsyncMock()
    mock_conn.rollback = AsyncMock()
    mock_cursor_cm = AsyncMock()
    mock_cursor = AsyncMock()
    mock_cursor_cm.__aenter__.return_value = mock_cursor
    mock_cursor_cm.__aexit__.return_value = None
    mock_conn.cursor.return_value = mock_cursor_cm
    mock_trans = AsyncMock()
    mock_conn.transaction.return_value = mock_trans
    mock_conn_cm.__aenter__.return_value = mock_conn
    mock_conn_cm.__aexit__.return_value = None
    mock_pool.connection.return_value = mock_conn_cm
    return mock_pool, mock_cursor


class TestPhase36HAOperations(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await close_db_pool()

    async def asyncTearDown(self):
        await close_db_pool()

    def test_database_settings_ha_and_pgbouncer_configuration(self):
        """Test 12: Validate DatabaseSettings Pydantic model for HA and PgBouncer parameters."""
        dummy_pwd = "test-placeholder-only"
        settings = DatabaseSettings(
            host="db-primary.internal",
            port=5432,
            db_name="travelbrain_prod",
            user="tb_admin",
            password=dummy_pwd,
            read_replica_host="db-replica.internal",
            read_replica_port=5433,
            replica_enabled=True,
            replica_fallback_to_primary=True,
            replica_max_lag_seconds=15.0,
            pgbouncer_host="pgbouncer.internal",
            pgbouncer_port=6432,
            use_pgbouncer=True,
        )
        # Verify DSN structure, host/port/db routing, and PgBouncer/replica selection
        # without repeating literal credential-bearing URI strings.
        self.assertIn("tb_admin@", settings.dsn.replace(f":{dummy_pwd}@", "@"))
        self.assertIn("db-primary.internal:5432/travelbrain_prod", settings.dsn)
        self.assertIn(
            "db-replica.internal:5433/travelbrain_prod",
            settings.read_replica_dsn,
        )
        self.assertIn(
            "pgbouncer.internal:6432/travelbrain_prod",
            settings.pgbouncer_dsn,
        )
        self.assertEqual(settings.effective_write_dsn, settings.pgbouncer_dsn)
        self.assertEqual(settings.effective_read_dsn, settings.read_replica_dsn)
        self.assertTrue(settings.replica_enabled)
        self.assertTrue(settings.replica_fallback_to_primary)
        self.assertEqual(settings.replica_max_lag_seconds, 15.0)

    async def test_primary_database_pool_initialization(self):
        """Test 1: Validate Primary DB connection pool initialization."""
        mock_pool, _ = build_mock_pool()
        with (
            patch("services.common.db.psycopg", new=MagicMock()),
            patch(
                "services.common.db.AsyncConnectionPool", return_value=mock_pool
            ) as mock_pool_cls,
            patch("services.common.db.get_settings") as mock_settings,
        ):
            mock_settings.return_value.app.environment = "development"
            mock_settings.return_value.db = DatabaseSettings(
                host="localhost", allow_dev_fallback=True
            )
            pool = await init_db_pool(service_name="bff_gateway", replica=False)
            self.assertIsNotNone(pool)
            mock_pool_cls.assert_called_once()

    async def test_read_replica_connection_pool_initialization(self):
        """Test 2: Validate Read Replica connection pool initialization."""
        mock_pool, _ = build_mock_pool()
        with (
            patch("services.common.db.psycopg", new=MagicMock()),
            patch("services.common.db.AsyncConnectionPool", return_value=mock_pool),
            patch("services.common.db.get_settings") as mock_settings,
        ):
            mock_settings.return_value.app.environment = "development"
            mock_settings.return_value.db = DatabaseSettings(
                host="primary.db",
                read_replica_host="replica.db",
                replica_enabled=True,
                allow_dev_fallback=True,
            )
            pool = await init_db_pool(service_name="synthesis_service", replica=True)
            self.assertIsNotNone(pool)
            self.assertEqual(pool, mock_pool)

    async def test_write_operations_always_use_primary_pool(self):
        """Test 3: Validate write operations always route to primary write pool."""
        mock_pool, _ = build_mock_pool()
        with patch(
            "services.common.db.init_db_pool", return_value=mock_pool
        ) as mock_init:
            async with get_db_connection(
                tenant_id="tenant_writer", replica=False
            ) as conn:
                self.assertIsNotNone(conn)
            mock_init.assert_called_with(service_name=None, replica=False)

    async def test_read_operations_route_to_read_replica(self):
        """Test 4: Validate read operations route to read replica pool when replica=True."""
        mock_pool, _ = build_mock_pool()
        with patch(
            "services.common.db.init_db_pool", return_value=mock_pool
        ) as mock_init:
            async with get_db_connection(
                tenant_id="tenant_reader", replica=True
            ) as conn:
                self.assertIsNotNone(conn)
            mock_init.assert_called_with(service_name=None, replica=True)

    async def test_consistency_sensitive_reads_use_primary_pool(self):
        """Test 5: Validate consistency-sensitive reads force replica=False for primary routing."""
        mock_pool, _ = build_mock_pool()
        with patch(
            "services.common.db.init_db_pool", return_value=mock_pool
        ) as mock_init:
            async with get_tenant_conn(
                tenant_id="tenant_sensitive",
                isolation_level="REPEATABLE READ",
                replica=False,
            ) as conn:
                self.assertIsNotNone(conn)
            mock_init.assert_called_with(service_name=None, replica=False)

    async def test_read_replica_unavailability_fallback_to_primary(self):
        """Test 6: Validate read-replica pool unavailability falls back explicitly to primary."""
        primary_pool, _ = build_mock_pool()
        with (
            patch("services.common.db.psycopg", new=MagicMock()),
            patch("services.common.db.AsyncConnectionPool") as mock_pool_cls,
            patch("services.common.db.get_settings") as mock_settings,
        ):
            mock_settings.return_value.app.environment = "development"
            mock_settings.return_value.db = DatabaseSettings(
                host="primary.db",
                read_replica_host="replica.db",
                replica_enabled=True,
                replica_fallback_to_primary=True,
                allow_dev_fallback=True,
            )

            def pool_side_effect(conninfo, **kwargs):
                if "replica.db" in conninfo:
                    raise RuntimeError("Replica connection refused")
                return primary_pool

            mock_pool_cls.side_effect = pool_side_effect
            pool = await init_db_pool(service_name="flight_service", replica=True)
            self.assertEqual(pool, primary_pool)

    async def test_primary_unavailability_fail_closed_in_production(self):
        """Test 7: Validate primary DB unavailability fails closed in production."""
        with (
            patch("services.common.db.psycopg", new=MagicMock()),
            patch("services.common.db.AsyncConnectionPool") as mock_pool_cls,
            patch("services.common.db.get_settings") as mock_settings,
        ):
            mock_settings.return_value.app.environment = "production"
            mock_settings.return_value.db = DatabaseSettings(
                host="primary.db",
                allow_dev_fallback=False,
            )
            mock_pool_cls.side_effect = RuntimeError("Primary DB Down")
            with self.assertRaises((ServiceUnavailableError, RuntimeError)) as ctx:
                await init_db_pool(service_name="bff_gateway", replica=False)
            self.assertIn("fail-closed persistence required", str(ctx.exception))

    async def test_connection_pool_exhaustion_exception(self):
        """Test 8: Validate pool timeout raises custom DatabasePoolExhaustedError."""
        mock_pool = MagicMock()
        mock_pool.connection.side_effect = Exception("pool timeout exhausted")
        with (
            patch("services.common.db.init_db_pool", return_value=mock_pool),
            self.assertRaises(DatabasePoolExhaustedError),
        ):
            async with get_tenant_conn(tenant_id="tenant_alpha"):
                pass

    async def test_pool_cleanup_and_teardown(self):
        """Test 9: Validate close_db_pool cleanly closes both write and read pools."""
        mock_write, _ = build_mock_pool()
        mock_read, _ = build_mock_pool()
        import services.common.db as db_mod

        db_mod._write_pool = mock_write
        db_mod._read_pool = mock_read
        db_mod._pool = mock_write
        await close_db_pool()
        self.assertTrue(mock_write.close.called)
        self.assertTrue(mock_read.close.called)
        self.assertIsNone(db_mod._write_pool)
        self.assertIsNone(db_mod._read_pool)
        self.assertIsNone(db_mod._pool)

    async def test_tenant_context_and_rls_propagation(self):
        """Test 10 & 11: Validate set_tenant_context execution and RLS policy compliance."""
        mock_pool, mock_cursor = build_mock_pool()
        with patch("services.common.db.init_db_pool", return_value=mock_pool):
            async with get_tenant_conn(tenant_id="tenant_org_99") as conn:
                self.assertIsNotNone(conn)
            called_sql = [call[0][0] for call in mock_cursor.execute.call_args_list]
            self.assertTrue(
                any(
                    "set_tenant_context" in sql or "app.current_tenant_id" in sql
                    for sql in called_sql
                )
            )

    def test_postgres_ha_and_pgbouncer_k8s_manifest_validation(self):
        """Test 13 & 14: Validate PostgreSQL HA & PgBouncer YAML manifest structures."""
        postgres_yaml_path = "/workspace/scratch/repo/k8s/postgres.yaml"
        pgbouncer_yaml_path = "/workspace/scratch/repo/k8s/pgbouncer.yaml"
        self.assertTrue(os.path.exists(postgres_yaml_path))
        self.assertTrue(os.path.exists(pgbouncer_yaml_path))
        with open(postgres_yaml_path, "r", encoding="utf-8") as f:
            pg_content = f.read()
        with open(pgbouncer_yaml_path, "r", encoding="utf-8") as f:
            pb_content = f.read()
        self.assertIn("postgres-primary", pg_content)
        self.assertIn("postgres-replica", pg_content)
        self.assertIn("wal_level = replica", pg_content)
        self.assertIn("hot_standby = on", pg_content)
        self.assertIn("pg_basebackup", pg_content)
        self.assertIn("standby.signal", pg_content)
        self.assertIn("pgbouncer-service", pb_content)
        self.assertIn("pool_mode = transaction", pb_content)
        self.assertIn("max_client_conn = 1000", pb_content)

    def test_alembic_007_performance_migration_structure(self):
        """Test 15 & 16: Validate Alembic Migration 007 and performance index creation."""
        mig_path = (
            "/workspace/scratch/repo/migrations/versions/007_phase3_ha_performance.py"
        )
        self.assertTrue(os.path.exists(mig_path))
        with open(mig_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn('revision: str = "007_phase3_ha_performance"', content)
        self.assertIn(
            'down_revision: str | None = "006_phase3_data_lifecycle"', content
        )
        self.assertIn("SET lock_timeout = '5s';", content)
        self.assertIn("idx_trips_tenant_user_status", content)
        self.assertIn("idx_itinerary_items_trip_day", content)
        self.assertIn("idx_budget_entries_trip", content)
        self.assertIn("idx_notifications_user_unread", content)
        self.assertIn("idx_provider_provenance_trip", content)

    def test_pitr_tooling_and_restoration_guide(self):
        """Test PITR backup and WAL retention pruning logic."""
        import tempfile

        with (
            tempfile.TemporaryDirectory() as tmp_wal,
            tempfile.TemporaryDirectory() as tmp_backup,
        ):
            pruned_b, pruned_w = prune_old_backups_and_wal(
                tmp_wal, tmp_backup, retention_days=30, dry_run=True
            )
            self.assertEqual(pruned_b, 0)
            self.assertEqual(pruned_w, 0)
        print_restore_instructions("2026-11-30 15:00:00 UTC")


if __name__ == "__main__":
    unittest.main()
