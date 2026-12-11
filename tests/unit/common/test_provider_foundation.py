"""
Unit tests for Provider Platform Foundation Step 1 & Step 2 (Catalog, Interface, Contracts, Exceptions).
"""

import unittest
from decimal import Decimal

from services.common.provider_models import (
    FlightSearchRequest,
    HotelSearchRequest,
)
from services.common.providers import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    FakeProviderAdapter,
    HealthState,
    ProviderCapabilityUnsupportedError,
    ProviderContext,
    ProviderNotFoundError,
    ProviderRegistry,
)


class TestProviderPlatformFoundation(unittest.IsolatedAsyncioTestCase):
    """Test suite asserting acceptance criteria for Step 1 & Step 2 of Phase 5.0."""

    def setUp(self) -> None:
        self.registry = ProviderRegistry()

    async def test_fake_provider_registration_and_execution_without_external_dependencies(
        self,
    ) -> None:
        """Step 2 Acceptance: A fake provider can be registered and executed without Redis, HTTP, MCP or DB dependencies."""
        fake_adapter = self.registry.register_fake(
            provider_id="mock_flight_provider",
            domain="flight",
            capabilities=["flight.search", "flight.status"],
        )

        self.assertEqual(fake_adapter.provider_id, "mock_flight_provider")
        self.assertEqual(fake_adapter.domain, "flight")
        self.assertIn("flight.search", fake_adapter.capabilities)

        # Validate credentials
        cred_res = await fake_adapter.validate_credentials()
        self.assertTrue(cred_res.is_valid)
        self.assertEqual(cred_res.status, CredentialStatus.VALID)

        # Probe health
        health = await fake_adapter.health_check()
        self.assertEqual(health.status, HealthState.HEALTHY)
        self.assertEqual(health.diagnostic_code, "OK")

        # Execute search operation via registry
        ctx = ProviderContext(tenant_id="tenant_test_1", currency="USD")
        req = FlightSearchRequest(destination="SFO", max_budget=Decimal("500.00"))

        res = await self.registry.execute_operation(
            domain="flight",
            operation="search",
            request=req,
            context=ctx,
        )

        self.assertIsNotNone(res)
        self.assertFalse(res.degraded)
        self.assertIn("tenant_test_1", res.text)
        self.assertEqual(res.provider_id, "mock_flight_provider")

        # Teardown
        await fake_adapter.close()
        self.assertTrue(fake_adapter._is_closed)

    async def test_capability_catalog_matrix_and_filtering(self) -> None:
        """Step 1 Acceptance: Provider inventory maintains explicit capability list and supports filtering."""
        fake_adapter = self.registry.register_fake(
            provider_id="mock_hotel_provider",
            domain="hotel",
            capabilities=["hotel.search", "hotel.recommendations"],
        )

        matrix = self.registry.get_capability_matrix(domain="hotel")
        self.assertIn("mock_hotel_provider", matrix)
        self.assertIn("hotel.search", matrix["mock_hotel_provider"])

        cap_meta = matrix["mock_hotel_provider"]["hotel.search"]
        self.assertIsInstance(cap_meta, CapabilityMetadata)
        self.assertEqual(cap_meta.status, CapabilityStatus.SUPPORTED)

        self.assertTrue(fake_adapter.supports_capability("hotel.search"))
        self.assertFalse(fake_adapter.supports_capability("hotel.unsupported_op"))

    async def test_unsupported_operation_rejection_before_execution(self) -> None:
        """Step 1 Acceptance: Unsupported operations are rejected before network calls."""
        fake_adapter = FakeProviderAdapter(
            provider_id="limited_weather_provider",
            domain="weather",
            supported_capabilities=["weather.search"],
        )
        self.registry.register(fake_adapter)

        # Attempting unsupported operation raises ProviderCapabilityUnsupportedError
        with self.assertRaises(ProviderCapabilityUnsupportedError) as cm:
            await self.registry.execute_operation(
                domain="weather",
                operation="weather.historical_archive",
                provider_id="limited_weather_provider",
                context=ProviderContext(tenant_id="tenant_a"),
            )

        self.assertEqual(cm.exception.error_code, "CAPABILITY_UNSUPPORTED")

    async def test_missing_provider_raises_provider_not_found(self) -> None:
        """Verify registry raises ProviderNotFoundError when no adapter matches request."""
        with self.assertRaises(ProviderNotFoundError) as cm:
            await self.registry.execute_operation(
                domain="transport",
                operation="route",
                context=ProviderContext(tenant_id="tenant_a"),
            )

        self.assertEqual(cm.exception.error_code, "PROVIDER_NOT_FOUND")

    async def test_typed_domain_models_decimal_money_and_explicit_nullables(
        self,
    ) -> None:
        """Step 2 Acceptance: Models use Decimal for money and preserve explicit nullable fields."""
        req = HotelSearchRequest(
            destination="Paris",
            max_price_per_night=Decimal("250.75"),
            currency="EUR",
        )

        self.assertEqual(req.destination, "Paris")
        self.assertEqual(req.max_price_per_night, Decimal("250.75"))
        self.assertEqual(req.currency, "EUR")
        self.assertIsNone(req.check_in_date)  # Explicit nullable, not coerced


if __name__ == "__main__":
    unittest.main()
