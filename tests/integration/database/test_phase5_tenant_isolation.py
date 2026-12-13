"""
Integration tests for Cross-Tenant Data Isolation (Section 13.4 - test_phase5_tenant_isolation.py).
"""

import unittest

from services.common.providers.cache import CacheKeyManager


class TestPhase5TenantIsolationIntegration(unittest.TestCase):
    def test_tenant_isolation_in_cache_and_keys(self):
        key_a = CacheKeyManager.build_cache_key(
            tenant_id="tenant_a",
            domain="flight",
            provider_id="amadeus",
            request_params={"origin": "LAX"},
        )
        key_b = CacheKeyManager.build_cache_key(
            tenant_id="tenant_b",
            domain="flight",
            provider_id="amadeus",
            request_params={"origin": "LAX"},
        )
        self.assertNotEqual(key_a, key_b)
