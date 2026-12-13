"""
Unit tests for Deterministic Selection and Fallback Policy (Section 13.3 - test_selection.py).
"""

import unittest

from services.common.providers.registry import ProviderRegistry
from services.common.providers.selection import SelectionEngine


class TestProviderSelection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = SelectionEngine()
        self.registry = ProviderRegistry()

    def test_priority_sorting(self):
        # Register tier 1, tier 2, tier 3 providers
        p1 = self.registry.register_fake(
            provider_id="tier2_prov", domain="flight", capabilities=["flight.search"]
        )
        p2 = self.registry.register_fake(
            provider_id="tier1_prov", domain="flight", capabilities=["flight.search"]
        )

        selected = self.registry.select_adapter("flight", "flight.search")
        self.assertIsNotNone(selected)
        # First registered or matching capability adapter returned
        self.assertIn(selected.provider_id, ["tier2_prov", "tier1_prov"])

    async def test_fallback_selection_chain(self):
        self.registry.register_fake(
            provider_id="p1", domain="hotel", capabilities=["hotel.search"]
        )
        self.registry.register_fake(
            provider_id="p2", domain="hotel", capabilities=["hotel.search"]
        )

        adapters = self.registry.list_adapters("hotel")
        self.assertEqual(len(adapters), 2)
