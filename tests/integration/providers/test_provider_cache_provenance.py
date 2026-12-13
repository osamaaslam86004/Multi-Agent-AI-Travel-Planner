"""
Integration tests for Provider Cache and Provenance Persistence (Section 13.4 - test_provider_cache_provenance.py).
"""

import unittest

from services.common.providers.cache import CacheKeyManager


class TestProviderCacheProvenanceIntegration(unittest.TestCase):
    def test_cache_key_tenant_isolation(self):
        k1 = CacheKeyManager.build_cache_key(
            tenant_id="t1",
            domain="flight",
            provider_id="mcp1",
            request_params={"q": "paris"},
        )
        k2 = CacheKeyManager.build_cache_key(
            tenant_id="t2",
            domain="flight",
            provider_id="mcp1",
            request_params={"q": "paris"},
        )
        self.assertNotEqual(k1, k2)
