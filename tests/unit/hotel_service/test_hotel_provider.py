"""
Behavioral unit tests for HotelProvider & ProviderRegistry integration.
Tests Tier 1 (Tavily MCP), Tier 2 (DuckDuckGo MCP), Tier 3 (Hardcoded Fallback),
tenant-scoped Redis cache isolation, and ProviderRegistry selection.
"""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from services.common.providers.registry import global_provider_registry
from services.common.schemas import ProviderResult
from services.hotel_service.provider import HotelProvider, mcp_breaker, tavily_breaker


@pytest.fixture(autouse=True)
def _reset_hotel_breakers():
    tavily_breaker._failure_count = 0
    tavily_breaker._state = "CLOSED"
    mcp_breaker._failure_count = 0
    mcp_breaker._state = "CLOSED"
    yield
    tavily_breaker._failure_count = 0
    tavily_breaker._state = "CLOSED"
    mcp_breaker._failure_count = 0
    mcp_breaker._state = "CLOSED"


class FakeRedisCache:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.setex_calls: list[tuple[str, int, str]] = []

    async def get(self, key: str):
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str):
        self.store[key] = value
        self.setex_calls.append((key, ttl, value))


class FakeMCPTool:
    def __init__(self, name: str, result_data: Any):
        self.name = name
        self.result_data = result_data
        self.args_schema = None

    async def ainvoke(self, args: dict[str, Any]):
        return self.result_data


class FakeMCPClient:
    def __init__(self, tools: list[Any]):
        self._tools = tools

    async def get_tools(self):
        return self._tools

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_tier1_tavily_mcp_success_and_tenant_cache_isolation():
    fake_redis = FakeRedisCache()
    provider = HotelProvider(redis_url="redis://localhost:6379/2")
    provider._redis = fake_redis

    tool = FakeMCPTool("tavily_search", "5-Star Luxury Grand Hotel Paris ($350/night)")
    fake_mcp_client = FakeMCPClient([tool])

    with (
        patch.object(
            provider, "_resolve_tavily_api_key", return_value="test-tavily-key"
        ),
        patch.object(
            provider, "get_tavily_mcp_client", AsyncMock(return_value=fake_mcp_client)
        ),
    ):
        res_a = await provider.search_hotels(
            query="Paris", dates="2026-06-01", tenant_id="tenant_a"
        )
        assert isinstance(res_a, ProviderResult)
        assert res_a.degraded is False
        assert res_a.source == "tavily_mcp"
        assert "Paris" in res_a.text
        assert len(fake_redis.setex_calls) == 1
        assert fake_redis.setex_calls[0][0].startswith("hotel:cache:tenant_a:")

        # Same tenant hits cache
        res_a_cached = await provider.search_hotels(
            query="Paris", dates="2026-06-01", tenant_id="tenant_a"
        )
        assert res_a_cached.degraded is False
        assert len(fake_redis.setex_calls) == 1

        # Different tenant gets new search
        res_b = await provider.search_hotels(
            query="Paris", dates="2026-06-01", tenant_id="tenant_b"
        )
        assert res_b.degraded is False
        assert len(fake_redis.setex_calls) == 2
        assert fake_redis.setex_calls[1][0].startswith("hotel:cache:tenant_b:")


@pytest.mark.asyncio
async def test_tier1_tavily_mcp_failover_to_tier2_duckduckgo_mcp():
    fake_redis = FakeRedisCache()
    provider = HotelProvider(redis_url="redis://localhost:6379/2")
    provider._redis = fake_redis

    ddg_tool = FakeMCPTool("duckduckgo_search", "Boutique Pod Hotel Tokyo ($90/night)")
    fake_ddg_client = FakeMCPClient([ddg_tool])

    with (
        patch.object(
            provider,
            "_fetch_tavily_mcp",
            AsyncMock(side_effect=RuntimeError("Tavily down")),
        ),
        patch.object(
            provider,
            "get_duckduckgo_mcp_client",
            AsyncMock(return_value=fake_ddg_client),
        ),
    ):
        res = await provider.search_hotels(query="Tokyo", tenant_id="tenant_a")
        assert res.degraded is False
        assert res.source == "duckduckgo_mcp"
        assert "Boutique Pod Hotel Tokyo" in res.text


@pytest.mark.asyncio
async def test_tier1_and_tier2_failure_falls_back_to_tier3_hardcoded_hotels():
    fake_redis = FakeRedisCache()
    provider = HotelProvider(redis_url="redis://localhost:6379/2")
    provider._redis = fake_redis

    with (
        patch.object(
            provider,
            "_fetch_tavily_mcp",
            AsyncMock(side_effect=RuntimeError("Tavily down")),
        ),
        patch.object(
            provider,
            "_fetch_duckduckgo_mcp",
            AsyncMock(side_effect=RuntimeError("DDG down")),
        ),
    ):
        res = await provider.search_hotels(query="Rome", tenant_id="tenant_a")
        assert res.degraded is True
        assert res.source == "fallback"
        assert "Live accommodation data unavailable" in res.text
        assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_hotel_mcp_adapter_registration_and_registry_selection():
    provider = HotelProvider(redis_url="redis://localhost:6379/2")

    adapter_tavily = global_provider_registry.get_adapter("hotel", "tavily_mcp")
    adapter_ddg = global_provider_registry.get_adapter("hotel", "duckduckgo_mcp")

    assert adapter_tavily is not None
    assert adapter_ddg is not None

    tool = FakeMCPTool("tavily_search", "Luxury Resort Kyoto ($400/night)")
    fake_mcp_client = FakeMCPClient([tool])

    with (
        patch.object(provider, "_resolve_tavily_api_key", return_value="test-key"),
        patch.object(
            provider, "get_tavily_mcp_client", AsyncMock(return_value=fake_mcp_client)
        ),
    ):
        selected = global_provider_registry.select_adapter("hotel", "hotel.search")
        assert selected is not None
        res = await selected.search(query="Kyoto", tenant_id="tenant_a")
        assert res.degraded is False
        assert res.source == "tavily_mcp"
