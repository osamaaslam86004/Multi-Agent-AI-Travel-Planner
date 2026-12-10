"""Behavioral unit tests for WeatherProvider (P5-B01 preflight)."""

import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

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


@pytest.mark.asyncio
async def test_live_weather_response_and_tenant_cache_isolation():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), dict(request.url.params)))
        return httpx.Response(
            200,
            json={
                "name": "Tokyo",
                "weather": [{"description": "clear sky"}],
                "main": {"temp": 18.5, "feels_like": 17.8, "humidity": 52},
                "wind": {"speed": 3.4},
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        fake_redis = FakeRedisCache()
        provider = WeatherProvider(
            api_key="test-owm-key",
            base_url="https://api.openweathermap.org/data/2.5",
            http_client=client,
        )
        provider._redis = fake_redis

        res_a = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
        )
        assert isinstance(res_a, ProviderResult)
        assert res_a.degraded is False
        assert res_a.source == "openweather"
        assert "clear sky" in res_a.text
        assert "18.5°C" in res_a.text
        assert len(calls) == 1
        assert len(fake_redis.setex_calls) == 1
        assert fake_redis.setex_calls[0][0].startswith("weather:cache:tenant_a:")

        # Same tenant hits cache without making another HTTP call
        res_a_cached = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
        )
        assert res_a_cached.degraded is False
        assert len(calls) == 1

        # Different tenant does NOT read tenant_a's cache entry
        res_b = await provider.get_weather(
            query="Tokyo", dates="2026-05-01", tenant_id="tenant_b"
        )
        assert res_b.degraded is False
        assert len(calls) == 2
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
async def test_upstream_http_error_falls_back_to_degraded_without_caching():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "upstream unavailable"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        fake_redis = FakeRedisCache()
        provider = WeatherProvider(
            api_key="test-owm-key",
            http_client=client,
        )
        provider._redis = fake_redis

        res = await provider.get_weather(query="Osaka", tenant_id="tenant_a")
        assert res.degraded is True
        assert res.source == "fallback"
        assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_redis_cache_outage_does_not_mask_live_weather_fetch():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "Paris",
                "weather": [{"description": "light rain"}],
                "main": {"temp": 14.0, "feels_like": 13.2, "humidity": 78},
                "wind": {"speed": 4.1},
            },
        )

    broken_redis = MagicMock()
    broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
    broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = WeatherProvider(api_key="test-owm-key", http_client=client)
        provider._redis = broken_redis

        res = await provider.get_weather(query="Paris", tenant_id="tenant_a")
        assert res.degraded is False
        assert res.source == "openweather"
        assert "light rain" in res.text
