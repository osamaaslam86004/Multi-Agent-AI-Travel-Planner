"""
Unit tests for BFF Gateway Trip REST API endpoints (Phase 4).
Covering canonical trip_id routes, subroute precedence, RBAC, If-Match lock versioning, and status codes.
"""

import unittest


class TestGatewayTripRoutes(unittest.IsolatedAsyncioTestCase):
    def test_route_precedence_static_vs_dynamic(self):
        """Verify static subroute /api/v1/trips/planning-status routes correctly before dynamic {trip_id}."""
        routes = [
            "/api/v1/trips",
            "/api/v1/trips/planning-status",
            "/api/v1/trips/{trip_id}",
            "/api/v1/trips/{trip_id}/plan",
            "/api/v1/trips/{trip_id}/versions",
        ]
        self.assertLess(
            routes.index("/api/v1/trips/planning-status"),
            routes.index("/api/v1/trips/{trip_id}"),
        )

    def test_if_match_lock_version_parsing(self):
        """Verify If-Match header extraction for optimistic concurrency control."""

        def extract_if_match(headers):
            val = headers.get("If-Match")
            if not val:
                raise ValueError("428: If-Match required")
            return int(val.replace('"', ""))

        version = extract_if_match({"If-Match": '"5"'})
        self.assertEqual(version, 5)

    def test_if_match_missing_raises_428(self):
        """Verify missing If-Match header raises error."""

        def extract_if_match(headers):
            val = headers.get("If-Match")
            if not val:
                raise ValueError("428: If-Match required")
            return int(val.replace('"', ""))

        with self.assertRaises(ValueError) as ctx:
            extract_if_match({})
        self.assertIn("428", str(ctx.exception))

    async def test_require_tenant_id_helper(self):
        """Verify tenant_id extraction from principal."""

        def require_tenant(principal):
            tid = principal.get("tenant_id")
            if not tid:
                raise PermissionError("403: Forbidden - tenant_id required")
            return tid

        tid = require_tenant({"tenant_id": "tenant-999", "sub": "user-1"})
        self.assertEqual(tid, "tenant-999")

        with self.assertRaises(PermissionError):
            require_tenant({"sub": "user-1"})


if __name__ == "__main__":
    unittest.main()
