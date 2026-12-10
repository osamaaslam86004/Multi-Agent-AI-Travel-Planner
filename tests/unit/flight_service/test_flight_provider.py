"""
Behavioral unit tests for FlightProvider, AviationStack MCP adapter, and Provider Registry integration.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.common.providers.registry import ProviderRegistry
from services.common.schemas import ProviderResult
from services.flight_service.adapters import AviationStackMCPAdapter
from services.flight_service.provider import (
    FlightProvider,
    flight_breaker,
    flight_mcp_breaker,
)


@pytest.fixture(autouse=True)
def _reset_flight_breakers():
    flight_breaker._failure_count = 0
    flight_breaker._state = "CLOSED"
    flight_mcp_breaker._failure_count = 0
    flight_mcp_breaker._state = "CLOSED"
    yield
    flight_breaker._failure_count = 0
    flight_breaker._state = "CLOSED"
    flight_mcp_breaker._failure_count = 0
    flight_mcp_breaker._state = "CLOSED"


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

    async def ainvoke(self, args: dict[str, Any]):
        return self.result_data


class FakeMCPClient:
    def __init__(self, tools: list[Any]):
        self._tools = tools

    async def get_tools(self):
        return self._tools


@pytest.mark.asyncio
async def test_live_flight_mcp_response_and_tenant_cache_isolation():
    tool = FakeMCPTool(
        name="search_flights",
        result_data={
            "text": "Flight AA100 from SFO to JFK: Scheduled 08:00 AM, On Time. Price: $350"
        },
    )
    fake_mcp_client = FakeMCPClient(tools=[tool])
    fake_redis = FakeRedisCache()

    provider = FlightProvider(api_key="test-aviationstack-key")
    provider._redis = fake_redis
    provider._mcp_client = fake_mcp_client

    # Tenant A request
    res_a = await provider.search_flights(
        query="SFO to JFK",
        departure_city="SFO",
        destination="JFK",
        dates="2026-12-15",
        tenant_id="tenant_a",
    )
    assert isinstance(res_a, ProviderResult)
    assert res_a.degraded is False
    assert res_a.source == "aviationstack_mcp"
    assert "Flight AA100" in res_a.text
    assert len(fake_redis.setex_calls) == 1
    assert fake_redis.setex_calls[0][0].startswith("flight:cache:tenant_a:")

    # Same tenant hits cache
    res_a_cached = await provider.search_flights(
        query="SFO to JFK",
        departure_city="SFO",
        destination="JFK",
        dates="2026-12-15",
        tenant_id="tenant_a",
    )
    assert res_a_cached.degraded is False
    assert res_a_cached.source == "aviationstack_mcp"

    # Different tenant does NOT read tenant_a's cache entry
    res_b = await provider.search_flights(
        query="SFO to JFK",
        departure_city="SFO",
        destination="JFK",
        dates="2026-12-15",
        tenant_id="tenant_b",
    )
    assert res_b.degraded is False
    assert len(fake_redis.setex_calls) == 2
    assert fake_redis.setex_calls[1][0].startswith("flight:cache:tenant_b:")


@pytest.mark.asyncio
async def test_unconfigured_api_key_returns_degraded_fallback_and_never_caches():
    fake_redis = FakeRedisCache()
    provider = FlightProvider(api_key="")
    provider._redis = fake_redis

    res = await provider.search_flights(query="LHR to CDG", tenant_id="tenant_a")
    assert res.degraded is True
    assert res.source == "fallback"
    assert "unavailable" in res.text.lower()
    assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_upstream_mcp_error_falls_back_to_degraded_without_caching():
    fake_mcp_client = MagicMock()
    fake_mcp_client.get_tools = AsyncMock(
        side_effect=RuntimeError("AviationStack MCP connection failed")
    )
    fake_redis = FakeRedisCache()

    provider = FlightProvider(api_key="test-key")
    provider._redis = fake_redis
    provider._mcp_client = fake_mcp_client

    res = await provider.search_flights(query="HND to LAX", tenant_id="tenant_a")
    assert res.degraded is True
    assert res.source == "fallback"
    assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_redis_cache_outage_does_not_mask_live_flight_mcp_fetch():
    tool = FakeMCPTool(
        name="search_flights",
        result_data="Flight SQ321 from SIN to LHR: Non-stop 13h 15m, $980",
    )
    fake_mcp_client = FakeMCPClient(tools=[tool])

    broken_redis = MagicMock()
    broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
    broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

    provider = FlightProvider(api_key="test-key")
    provider._redis = broken_redis
    provider._mcp_client = fake_mcp_client

    res = await provider.search_flights(query="SIN to LHR", tenant_id="tenant_a")
    assert res.degraded is False
    assert res.source == "aviationstack_mcp"
    assert "Flight SQ321" in res.text


def test_mcp_output_normalization():
    assert (
        FlightProvider._normalize_mcp_output("  Flight raw text ") == "Flight raw text"
    )
    assert (
        FlightProvider._normalize_mcp_output({"result": "Flight 101"}) == "Flight 101"
    )
    assert (
        FlightProvider._normalize_mcp_output(["Flight A", "Flight B"])
        == "Flight A\nFlight B"
    )


@pytest.mark.asyncio
async def test_flight_mcp_adapter_registration_and_registry_selection():
    tool = FakeMCPTool(
        name="search_flights",
        result_data="Flight BA117 LHR to JFK: 08:25 AM, $620",
    )
    fake_mcp_client = FakeMCPClient(tools=[tool])
    provider = FlightProvider(api_key="test-key")
    provider._mcp_client = fake_mcp_client

    registry = ProviderRegistry()
    adapter = AviationStackMCPAdapter(provider=provider)
    registry.register(adapter)

    # Capability lookup & selection
    selected = registry.select_provider(domain="flight", capability="flight.search")
    assert selected is not None
    assert selected.provider_id == "aviationstack_mcp"
    assert await selected.is_healthy() is True

    # Search execution via adapter through registry
    res = await selected.search(query="LHR to JFK", tenant_id="tenant_a")
    assert res.degraded is False
    assert res.source == "aviationstack_mcp"
    assert "Flight BA117" in res.text
