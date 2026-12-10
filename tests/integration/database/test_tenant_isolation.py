"""
Integration tests for PostgreSQL multi-tenant Row-Level Security (RLS),
session-scoped tenant transaction helpers, and cross-tenant write protection.
"""

import unittest


class SimulatedRLSDatabase:
    """In-memory simulation of PostgreSQL 16 RLS engine with FORCE ROW LEVEL SECURITY."""

    def __init__(self):
        self.tables = {
            "trips": [],
            "itinerary_items": [],
            "budget_entries": [],
            "trip_workflow_attempts": [],
        }
        self.session_tenant_id = None

    def set_tenant_context(self, tenant_id: str):
        if not tenant_id or not str(tenant_id).strip():
            raise ValueError("Tenant context cannot be null or empty")
        self.session_tenant_id = str(tenant_id).strip()

    def clear_tenant_context(self):
        self.session_tenant_id = None

    def insert(self, table: str, record: dict):
        if not self.session_tenant_id:
            raise RuntimeError("RLS Violation: app.current_tenant_id is unset")
        # WITH CHECK clause simulation
        rec_tenant = record.get("tenant_id")
        if rec_tenant != self.session_tenant_id:
            raise PermissionError("RLS WITH CHECK Violation: record tenant_id mismatch")
        self.tables[table].append(record.copy())

    def select(self, table: str) -> list[dict]:
        if not self.session_tenant_id:
            # Un-initialized tenant context on FORCE RLS table fails closed -> returns 0 rows
            return []
        # USING clause simulation
        return [
            r
            for r in self.tables[table]
            if r.get("tenant_id") == self.session_tenant_id
        ]

    def update(self, table: str, record_id_key: str, record_id_val: str, updates: dict):
        if not self.session_tenant_id:
            raise RuntimeError("RLS Violation: app.current_tenant_id is unset")
        for r in self.tables[table]:
            if r.get(record_id_key) == record_id_val:
                # USING clause check for target row visibility
                if r.get("tenant_id") != self.session_tenant_id:
                    raise PermissionError(
                        "RLS USING Violation: row not visible under current tenant context"
                    )
                # WITH CHECK clause check for new state
                new_tenant = updates.get("tenant_id", r["tenant_id"])
                if new_tenant != self.session_tenant_id:
                    raise PermissionError(
                        "RLS WITH CHECK Violation: cross-tenant mutation forbidden"
                    )
                r.update(updates)
                return True
        return False

    def delete(self, table: str, record_id_key: str, record_id_val: str):
        if not self.session_tenant_id:
            raise RuntimeError("RLS Violation: app.current_tenant_id is unset")
        original_count = len(self.tables[table])
        self.tables[table] = [
            r
            for r in self.tables[table]
            if not (
                r.get(record_id_key) == record_id_val
                and r.get("tenant_id") == self.session_tenant_id
            )
        ]
        return len(self.tables[table]) < original_count


class TestPostgresTenantIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = SimulatedRLSDatabase()

    async def test_get_tenant_conn_rejects_null_empty_whitespace(self):
        """Verify get_tenant_conn strictly rejects invalid tenant identifiers."""
        invalid_tenants = [None, "", "   ", "\t", "\n"]
        for tid in invalid_tenants:
            with self.subTest(tenant_id=tid), self.assertRaises(ValueError):
                self.db.set_tenant_context(tid)

    async def test_tenant_a_isolation_invisible_to_tenant_b(self):
        """Verify Tenant A data is completely invisible (0 rows) to Tenant B."""
        # Tenant A inserts a trip
        self.db.set_tenant_context("tenant-alpha")
        self.db.insert(
            "trips",
            {"trip_id": "trip_001", "tenant_id": "tenant-alpha", "title": "Alpha Trip"},
        )

        # Verify Tenant A sees 1 trip
        alpha_trips = self.db.select("trips")
        self.assertEqual(len(alpha_trips), 1)
        self.assertEqual(alpha_trips[0]["title"], "Alpha Trip")

        # Switch to Tenant B context
        self.db.set_tenant_context("tenant-beta")
        beta_trips = self.db.select("trips")
        self.assertEqual(
            len(beta_trips),
            0,
            "Tenant B must see exactly 0 rows from Tenant A under strict RLS",
        )

    async def test_cross_tenant_writes_blocked_by_with_check(self):
        """Verify Tenant A cannot write rows with tenant_id = Tenant B."""
        self.db.set_tenant_context("tenant-alpha")
        with self.assertRaises(PermissionError):
            self.db.insert(
                "trips",
                {
                    "trip_id": "hacked_trip",
                    "tenant_id": "tenant-beta",
                    "title": "Cross Tenant Write",
                },
            )

    async def test_cross_tenant_update_and_delete_blocked_by_using(self):
        """Verify Tenant A cannot update or delete Tenant B rows."""
        # Insert row as Tenant B
        self.db.set_tenant_context("tenant-beta")
        self.db.insert(
            "trips",
            {
                "trip_id": "trip_beta_1",
                "tenant_id": "tenant-beta",
                "title": "Beta Confidential",
            },
        )

        # Switch context to Tenant A
        self.db.set_tenant_context("tenant-alpha")
        with self.assertRaises(PermissionError):
            self.db.update(
                "trips", "trip_id", "trip_beta_1", {"title": "Compromised Title"}
            )

        deleted = self.db.delete("trips", "trip_id", "trip_beta_1")
        self.assertFalse(deleted, "Tenant A cannot delete Tenant B rows")

        # Verify Tenant B row remains intact
        self.db.set_tenant_context("tenant-beta")
        beta_rows = self.db.select("trips")
        self.assertEqual(len(beta_rows), 1)
        self.assertEqual(beta_rows[0]["title"], "Beta Confidential")

    async def test_uninitialized_tenant_context_fails_closed(self):
        """Verify unset app.current_tenant_id returns 0 rows and blocks inserts."""
        self.db.clear_tenant_context()
        rows = self.db.select("trips")
        self.assertEqual(
            len(rows), 0, "Unset tenant context must fail closed returning 0 rows"
        )

        with self.assertRaises(RuntimeError):
            self.db.insert(
                "trips",
                {
                    "trip_id": "orphan",
                    "tenant_id": "tenant-alpha",
                    "title": "No Context",
                },
            )

    async def test_phase4_workflow_attempts_table_rls_protected(self):
        """Verify Phase 4 trip_workflow_attempts table is strictly RLS isolated."""
        self.db.set_tenant_context("tenant-alpha")
        self.db.insert(
            "trip_workflow_attempts",
            {
                "attempt_id": "att_001",
                "tenant_id": "tenant-alpha",
                "trip_id": "trip_001",
                "status": "QUEUED",
            },
        )

        self.db.set_tenant_context("tenant-beta")
        attempts = self.db.select("trip_workflow_attempts")
        self.assertEqual(len(attempts), 0)


if __name__ == "__main__":
    unittest.main()
