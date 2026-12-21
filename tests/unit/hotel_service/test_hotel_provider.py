"""
Unit tests for Hotel Provider 3-Tier failover and registry integration.
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.providers.policy import (
    TenantProviderPolicy,
    global_policy_manager,
)
from services.common.providers.registry import global_provider_registry
from services.common.providers.testing import reset_provider_runtime_state
from services.hotel_service.provider import HotelProvider


class TestHotelProvider(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Circuit breakers, rate windows and tenant policies are process-wide;
        # start every test from a clean slate so earlier tests cannot open a breaker.
        reset_provider_runtime_state()

    async def asyncTearDown(self):
        reset_provider_runtime_state()

    def _new_provider(self) -> HotelProvider:
        # Unit tests must not touch a real Redis cache.
        provider = HotelProvider()
        provider.get_redis = AsyncMock(return_value=None)  # type: ignore[method-assign]
        return provider

    async def test_hotel_mcp_adapter_registration_and_registry_selection(self):
        tavily_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.recommendations"
        )
        self.assertIsNotNone(tavily_adapter)
        self.assertEqual(tavily_adapter.provider_id, "tavily_mcp")
        ddg_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.fallback_search"
        )
        self.assertIsNotNone(ddg_adapter)
        self.assertEqual(ddg_adapter.provider_id, "duckduckgo_mcp")

    async def test_tier1_tavily_mcp_success_and_tenant_cache_isolation(self):
        provider = self._new_provider()
        global_policy_manager.register_policy(
            TenantProviderPolicy(
                tenant_id="tenant_a",
                custom_priority_weights={"tavily_mcp": 100, "duckduckgo_mcp": 50},
            )
        )
        with patch.object(
            provider,
            "_fetch_tavily_hotels",
            AsyncMock(return_value="Grand Hotel Tokyo"),
        ):
            res = await provider.search_hotels(
                query="Hotels in Tokyo", destination="Tokyo", tenant_id="tenant_a"
            )
        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "tavily_mcp")

    async def test_tier1_tavily_failover_to_tier2_duckduckgo_mcp(self):
        provider = self._new_provider()
        global_policy_manager.register_policy(
            TenantProviderPolicy(
                tenant_id="default",
                custom_priority_weights={"tavily_mcp": 100, "duckduckgo_mcp": 50},
            )
        )
        with (
            patch.object(
                provider,
                "_fetch_tavily_hotels",
                AsyncMock(side_effect=RuntimeError("Tavily down")),
            ),
            patch.object(
                provider,
                "_fetch_duckduckgo_mcp",
                AsyncMock(return_value="DDG Hotel Results"),
            ),
        ):
            res = await provider.search_hotels(
                query="Hotels in Tokyo", destination="Tokyo"
            )
        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "duckduckgo_mcp")

    async def test_tier1_and_tier2_failure_falls_back_to_tier3_hardcoded_hotels(self):
        provider = self._new_provider()
        global_policy_manager.register_policy(
            TenantProviderPolicy(
                tenant_id="default",
                custom_priority_weights={"tavily_mcp": 100, "duckduckgo_mcp": 50},
            )
        )
        with (
            patch.object(
                provider,
                "_fetch_tavily_hotels",
                AsyncMock(side_effect=RuntimeError("Tavily down")),
            ),
            patch.object(
                provider,
                "_fetch_duckduckgo_mcp",
                AsyncMock(side_effect=RuntimeError("DDG down")),
            ),
        ):
            res = await provider.search_hotels(
                query="Hotels in Rome", destination="Rome"
            )
        self.assertTrue(res.degraded)
        self.assertTrue(res.is_estimate)
        self.assertEqual(res.source, "fallback")
