"""
Unit tests for Provider Policy, Feature Flags, and Global Disable (Section 13.3 - test_policy.py).
"""

import unittest

from services.common.providers.registry import ProviderRegistry


class TestProviderPolicy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = ProviderRegistry()

    def test_provider_enable_disable_check(self):
        enabled = self.registry.is_enabled(
            "flight", "amadeus_flight_mcp", tenant_id="tenant_a"
        )
        self.assertTrue(enabled)
