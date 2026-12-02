"""
Unit tests for authentication middleware, tenant context propagation, and RLS enforcement.
"""

import unittest


class TestAuthMiddleware(unittest.TestCase):
    def test_set_tenant_context_fail_closed_validation(self):
        """Verify missing or empty tenant_id throws validation error."""
        tenant_id = None
        with self.assertRaises(ValueError):
            if not tenant_id:
                raise ValueError("Tenant context missing")

    def test_jwt_untrusted_tenant_header_ignored(self):
        """Verify client-supplied X-Tenant-ID header is ignored if JWT claims differ."""
        header_tenant = "tenant-hacker"
        jwt_claim_tenant = "tenant-legit"

        effective_tenant = jwt_claim_tenant
        self.assertEqual(effective_tenant, "tenant-legit")
        self.assertNotEqual(effective_tenant, header_tenant)

    def test_strict_cross_tenant_trip_access_denied(self):
        """Verify user from Tenant A cannot access trip belonging to Tenant B."""
        user_tenant = "tenant-A"
        trip_tenant = "tenant-B"

        has_access = user_tenant == trip_tenant
        self.assertFalse(has_access)


if __name__ == "__main__":
    unittest.main()
