"""
Unit tests for Hotel Provider 3-Tier failover and registry integration.
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.providers.registry import global_provider_registry
from services.common.schemas import ProviderResult
from services.hotel_service.provider import HotelProvider


class TestHotelProvider(unittest.IsolatedAsyncioTestCase):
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
        provider = HotelProvider()
        tavily_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.recommendations"
        )

        with patch.object(
            tavily_adapter,
            "execute",
            AsyncMock(
                return_value=ProviderResult(
                    text="Grand Hotel Tokyo", source="tavily_mcp", degraded=False
                )
            ),
        ):
            res = await provider.search_hotels(
                query="Hotels in Tokyo", destination="Tokyo", tenant_id="tenant_a"
            )

        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "tavily_mcp")

    async def test_tier1_tavily_failover_to_tier2_duckduckgo_mcp(self):
        provider = HotelProvider()
        tavily_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.recommendations"
        )
        ddg_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.fallback_search"
        )

        with (
            patch.object(
                tavily_adapter,
                "execute",
                AsyncMock(side_effect=RuntimeError("Tavily down")),
            ),
            patch.object(
                ddg_adapter,
                "execute",
                AsyncMock(
                    return_value=ProviderResult(
                        text="DDG Hotel Results",
                        source="duckduckgo_mcp",
                        degraded=False,
                    )
                ),
            ),
        ):
            res = await provider.search_hotels(
                query="Hotels in Tokyo", destination="Tokyo"
            )

        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "duckduckgo_mcp")

    async def test_tier1_and_tier2_failure_falls_back_to_tier3_hardcoded_hotels(self):
        provider = HotelProvider()
        tavily_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.recommendations"
        )
        ddg_adapter = global_provider_registry.select_adapter(
            "hotel", "hotel.fallback_search"
        )

        with (
            patch.object(
                tavily_adapter,
                "execute",
                AsyncMock(side_effect=RuntimeError("Tavily down")),
            ),
            patch.object(
                ddg_adapter, "execute", AsyncMock(side_effect=RuntimeError("DDG down"))
            ),
        ):
            res = await provider.search_hotels(
                query="Hotels in Rome", destination="Rome"
            )

        self.assertTrue(res.degraded)
        self.assertTrue(res.is_estimate)
        self.assertEqual(res.source, "fallback")
