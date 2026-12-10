"""
Behavioral unit tests for WeatherProvider & ProviderRegistry integration.
Tests OpenWeather MCP, tenant-scoped Redis cache isolation, circuit breaker fallback,
and ProviderRegistry adapter registration.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.common.providers.registry import global_provider_registry
from services.common.schemas import ProviderResult
from services.weather_service.provider import WeatherProvider, weather_breaker


@pytest.fixture(autouse=True)
def _reset_weather_breaker():
    weather_breaker._failure_count = 0
    weather_breaker._state = "CLOSED"
    yield
    weather_breaker._failure_count = 0
    weather_breaker._state = "CLOSED"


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
async def test_live_weather_mcp_response_and_tenant_cache_isolation():
    fake_redis = FakeRedisCache()
    provider = WeatherProvider(api_key="test-owm-key")
    provider._redis = fake_redis

    tool = FakeMCPTool("get_weather", "clear sky, 18.5°C")
    fake_mcp_client = FakeMCPClient([tool])

    with patch.object(
        provider, "get_mcp_client", AsyncMock(return_value=fake_mcp_client)
    ):
        res_a = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
        )
        assert isinstance(res_a, ProviderResult)
        assert res_a.degraded is False
        assert res_a.source == "openweather_mcp"
        assert "clear sky" in res_a.text
        assert len(fake_redis.setex_calls) == 1
        assert fake_redis.setex_calls[0][0].startswith("weather:cache:tenant_a:")

        # Same tenant hits cache without invoking MCP again
        res_a_cached = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
        )
        assert res_a_cached.degraded is False
        assert len(fake_redis.setex_calls) == 1

        # Different tenant gets fresh call
        res_b = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_b"
        )
        assert res_b.degraded is False
        assert len(fake_redis.setex_calls) == 2
        assert fake_redis.setex_calls[1][0].startswith("weather:cache:tenant_b:")


@pytest.mark.asyncio
async def test_unconfigured_api_key_returns_degraded_fallback_and_never_caches():
    fake_redis = FakeRedisCache()
    provider = WeatherProvider(api_key="")
    provider._redis = fake_redis

    res = await provider.get_weather(query="Kyoto", tenant_id="tenant_a")
    assert res.degraded is True
    assert res.source == "fallback"
    assert "unavailable" in res.text.lower()
    assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_upstream_mcp_error_falls_back_to_degraded_without_caching():
    fake_redis = FakeRedisCache()
    provider = WeatherProvider(api_key="test-owm-key")
    provider._redis = fake_redis

    with patch.object(
        provider,
        "get_mcp_client",
        AsyncMock(side_effect=RuntimeError("OpenWeather MCP error")),
    ):
        res = await provider.get_weather(query="Osaka", tenant_id="tenant_a")
        assert res.degraded is True
        assert res.source == "fallback"
        assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_redis_cache_outage_does_not_mask_live_weather_mcp_fetch():
    broken_redis = MagicMock()
    broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
    broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

    provider = WeatherProvider(api_key="test-owm-key")
    provider._redis = broken_redis

    tool = FakeMCPTool("get_weather", "light rain, 14°C")
    fake_mcp_client = FakeMCPClient([tool])

    with patch.object(
        provider, "get_mcp_client", AsyncMock(return_value=fake_mcp_client)
    ):
        res = await provider.get_weather(query="Paris", tenant_id="tenant_a")
        assert res.degraded is False
        assert res.source == "openweather_mcp"
        assert "light rain" in res.text


@pytest.mark.asyncio
async def test_weather_mcp_adapter_registration_and_registry_selection():
    provider = WeatherProvider(api_key="test-key")
    adapter = global_provider_registry.get_adapter("weather", "openweather_mcp")

    assert adapter is not None
    assert adapter.provider_id == "openweather_mcp"
    assert "weather.search" in adapter.capabilities

    tool = FakeMCPTool("get_weather", "sunny, 22°C")
    fake_mcp_client = FakeMCPClient([tool])

    with patch.object(
        provider, "get_mcp_client", AsyncMock(return_value=fake_mcp_client)
    ):
        selected = global_provider_registry.select_adapter("weather", "weather.search")
        assert selected is not None
        res = await selected.search(query="Madrid", tenant_id="tenant_a")
        assert res.degraded is False
        assert res.source == "openweather_mcp"
