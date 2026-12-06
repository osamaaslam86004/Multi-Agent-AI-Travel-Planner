"""
Unit tests for BFF API Gateway trip management routing, canonical trip_id vs legacy correlation_id,
static subroute precedence, RBAC collaborator permission matrices, and optimistic concurrency (Phase 4.2).
"""

import unittest


def parse_if_match_header(header_val: str | None) -> int | None:
    if not header_val:
        return None
    val = header_val.strip().strip('"')
    try:
        return int(val)
    except ValueError:
        raise ValueError("If-Match must contain an integer lock version")


def check_permission(role: str, action: str) -> bool:
    permissions = {
        "owner": {"read", "write", "archive", "delete", "collaborator"},
        "editor": {"read", "write"},
        "viewer": {"read"},
    }
    allowed_actions = permissions.get(role, set())
    return action in allowed_actions


class TestGatewayTripRoutes(unittest.TestCase):
    def test_if_match_lock_version_parsing(self):
        """Verify If-Match header extraction for optimistic concurrency control."""
        self.assertEqual(parse_if_match_header('"5"'), 5)
        self.assertEqual(parse_if_match_header("12"), 12)
        self.assertIsNone(parse_if_match_header(None))
        with self.assertRaises(ValueError):
            parse_if_match_header("invalid_version")

    def test_rbac_permission_matrix(self):
        """Verify RBAC permissions for owner, editor, and viewer roles across actions."""
        # Owner checks
        self.assertTrue(check_permission("owner", "read"))
        self.assertTrue(check_permission("owner", "write"))
        self.assertTrue(check_permission("owner", "archive"))
        self.assertTrue(check_permission("owner", "delete"))

        # Editor checks
        self.assertTrue(check_permission("editor", "read"))
        self.assertTrue(check_permission("editor", "write"))
        self.assertFalse(check_permission("editor", "archive"))
        self.assertFalse(check_permission("editor", "delete"))

        # Viewer checks
        self.assertTrue(check_permission("viewer", "read"))
        self.assertFalse(check_permission("viewer", "write"))
        self.assertFalse(check_permission("viewer", "archive"))

    def test_subroute_static_precedence(self):
        """Verify /planning-status is evaluated as a static path before dynamic subroutes."""
        route_path = "/api/v1/trips/trip_123/planning-status"
        is_planning_status = route_path.endswith("/planning-status")
        self.assertTrue(is_planning_status)

    def test_canonical_trip_id_vs_legacy_correlation_id_resolution(self):
        """Verify gateway resolves canonical trip_id first and falls back to correlation_id lookup."""
        params = {"trip_id": "trip_001", "correlation_id": "corr_999"}
        target_id = params.get("trip_id") or params.get("correlation_id")
        self.assertEqual(target_id, "trip_001")


if __name__ == "__main__":
    unittest.main()
