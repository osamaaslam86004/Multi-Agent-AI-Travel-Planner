"""
Unit tests for Provider Registry and Capability Matrix (Section 13.3 - test_registry.py).
"""

import unittest

from services.common.providers.exceptions import ProviderNotFoundError
from services.common.providers.registry import ProviderRegistry


class TestProviderRegistry(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = ProviderRegistry()

    def test_register_and_duplicate_rejection(self):
        adapter1 = self.registry.register_fake(provider_id="prov_1", domain="flight")
        self.assertIsNotNone(adapter1)
        with self.assertRaises(ValueError):
            self.registry.register_fake(
                provider_id="prov_1", domain="flight", allow_override=False
            )

    def test_register_override(self):
        adapter1 = self.registry.register_fake(provider_id="prov_1", domain="flight")
        adapter2 = self.registry.register_fake(
            provider_id="prov_1", domain="flight", allow_override=True
        )
        self.assertEqual(self.registry.get_adapter("flight", "prov_1"), adapter2)

    def test_capability_matrix_lookup(self):
        self.registry.register_fake(
            provider_id="prov_1",
            domain="flight",
            capabilities=["flight.search", "flight.status"],
        )
        matrix = self.registry.get_capability_matrix("flight")
        self.assertIn("prov_1", matrix)
        self.assertIn("flight.search", matrix["prov_1"])

    def test_select_adapter_filtering(self):
        self.registry.register_fake(
            provider_id="flight_prov", domain="flight", capabilities=["flight.search"]
        )
        self.registry.register_fake(
            provider_id="hotel_prov", domain="hotel", capabilities=["hotel.search"]
        )

        selected = self.registry.select_adapter("flight", capability="flight.search")
        self.assertIsNotNone(selected)
        self.assertEqual(selected.provider_id, "flight_prov")

        no_match = self.registry.select_adapter(
            "flight", capability="flight.nonexistent"
        )
        self.assertIsNone(no_match)

    async def test_execute_no_provider_found(self):
        with self.assertRaises(ProviderNotFoundError):
            await self.registry.execute_operation("flight", "search")
