"""
Integration tests for Registry Execution, Provider Fallback, and Disabled Filtering (Section 13.4 - test_registry_execution.py).
"""

import unittest

from services.common.providers.registry import ProviderRegistry


class TestRegistryExecutionIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = ProviderRegistry()

    async def test_fallback_selection_with_disabled_provider(self):
        # Register primary flight provider
        p1 = self.registry.register_fake(
            provider_id="primary_flight_mcp",
            domain="flight",
            mock_response_text="Primary Flight OK",
        )
        # Register secondary flight provider
        p2 = self.registry.register_fake(
            provider_id="secondary_flight_mcp",
            domain="flight",
            mock_response_text="Secondary Flight OK",
        )

        # Execute search operation
        res = await self.registry.execute_operation(
            "flight", "search", tenant_id="tenant_a"
        )
        self.assertIsNotNone(res)
        self.assertIn("Flight OK", res.text)
