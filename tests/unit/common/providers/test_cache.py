"""
Unit tests for Provider Cache Key Construction & TTL (Section 13.3 - test_cache.py).
"""

import unittest

from services.common.providers.cache import CacheKeyManager


class TestProviderCache(unittest.TestCase):
    def test_canonical_key_generation(self):
        key1 = CacheKeyManager.build_cache_key(
            tenant_id="tenant_a",
            domain="flight",
            provider_id="amadeus",
            request_params={"origin": "NYC", "destination": "PAR"},
        )
        key2 = CacheKeyManager.build_cache_key(
            tenant_id="tenant_a",
            domain="flight",
            provider_id="amadeus",
            request_params={"destination": "PAR", "origin": "NYC"},
        )
        self.assertEqual(key1, key2)

    def test_tenant_key_isolation(self):
        key_a = CacheKeyManager.build_cache_key(
            tenant_id="tenant_a",
            domain="flight",
            provider_id="amadeus",
            request_params={"origin": "NYC"},
        )
        key_b = CacheKeyManager.build_cache_key(
            tenant_id="tenant_b",
            domain="flight",
            provider_id="amadeus",
            request_params={"origin": "NYC"},
        )
        self.assertNotEqual(key_a, key_b)
