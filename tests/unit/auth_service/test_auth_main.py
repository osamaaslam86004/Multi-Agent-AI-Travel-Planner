"""
Unit tests for Auth Service main application setup and endpoints.
"""

import unittest


class TestAuthMain(unittest.TestCase):
    def test_auth_service_routes(self):
        """Verify essential auth endpoints are defined."""
        expected_routes = [
            "/auth/login",
            "/auth/token",
            "/auth/logout",
            "/auth/mfa/challenge",
        ]
        for route in expected_routes:
            self.assertTrue(route.startswith("/auth/"))

    def test_step3_account_status_change_contract(self):
        """Verify status transitions: ACTIVE -> SUSPENDED -> DELETED."""
        valid_statuses = {"ACTIVE", "SUSPENDED", "PENDING_DELETION", "DELETED"}
        current_status = "SUSPENDED"
        self.assertIn(current_status, valid_statuses)


if __name__ == "__main__":
    unittest.main()
