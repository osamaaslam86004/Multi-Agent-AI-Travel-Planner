"""Behavioral unit tests for WeatherProvider with OpenWeather MCP integration."""

from unittest.mock import AsyncMock, MagicMock

try:
    import pytest
except ImportError:

    class _PytestMock:
        class mark:
            @staticmethod
            def asyncio(func):
                return func

        @staticmethod
        def fixture(*args, **kwargs):
            def decorator(func):
                return func

            return decorator

    pytest = _PytestMock()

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


class DummyMCPTool:
    def __init__(
        self,
        name: str = "get_weather",
        output: str | dict = "Weather Forecast for 'Tokyo': clear sky, 18.5°C",
    ):
        self.name = name
        self.output = output
        self.invoked_args = []

    async def ainvoke(self, args: dict):
        self.invoked_args.append(args)
        return self.output


class DummyMCPClient:
    def __init__(self, tools: list | None = None):
        self.tools = tools or [DummyMCPTool()]

    async def get_tools(self):
        return self.tools


@pytest.mark.asyncio
async def test_live_weather_mcp_response_and_tenant_cache_isolation():
    tool = DummyMCPTool(
        name="get_weather",
        output={
            "text": "Weather Forecast for 'Tokyo': clear sky, 18.5°C (feels like 17.8°C), Humidity: 52%, Wind: 3.4 m/s"
        },
    )
    mcp_client = DummyMCPClient(tools=[tool])
    fake_redis = FakeRedisCache()

    provider = WeatherProvider(
        api_key="test-owm-key",
        mcp_client=mcp_client,
    )
    provider._redis = fake_redis

    res_a = await provider.get_weather(
        query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
    )
    assert isinstance(res_a, ProviderResult)
    assert res_a.degraded is False
    assert res_a.source == "openweather_mcp"
    assert "Tokyo" in res_a.text
    assert "clear sky" in res_a.text
    assert len(tool.invoked_args) == 1
    assert len(fake_redis.setex_calls) == 1
    assert fake_redis.setex_calls[0][0].startswith("weather:cache:tenant_a:")

    # Same tenant hits cache without invoking MCP again
    res_a_cached = await provider.get_weather(
        query="Tokyo", dates="2026-05-01", tenant_id="tenant_a"
    )
    assert res_a_cached.degraded is False
    assert res_a_cached.source == "openweather_mcp"
    assert len(tool.invoked_args) == 1

    # Different tenant does NOT read tenant_a's cache entry
    res_b = await provider.get_weather(
        query="Tokyo", dates="2026-05-01", tenant_id="tenant_b"
    )
    assert res_b.degraded is False
    assert len(tool.invoked_args) == 2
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
    tool = MagicMock()
    tool.name = "get_weather"
    tool.ainvoke = AsyncMock(
        side_effect=RuntimeError("OpenWeather MCP connection failed")
    )

    mcp_client = DummyMCPClient(tools=[tool])
    fake_redis = FakeRedisCache()
    provider = WeatherProvider(
        api_key="test-owm-key",
        mcp_client=mcp_client,
    )
    provider._redis = fake_redis

    res = await provider.get_weather(query="Osaka", tenant_id="tenant_a")
    assert res.degraded is True
    assert res.source == "fallback"
    assert fake_redis.setex_calls == []


@pytest.mark.asyncio
async def test_redis_cache_outage_does_not_mask_live_weather_mcp_fetch():
    tool = DummyMCPTool(
        name="weather_get",
        output="Weather Forecast for 'Paris': light rain, 14.0°C",
    )
    mcp_client = DummyMCPClient(tools=[tool])
    broken_redis = MagicMock()
    broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
    broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

    provider = WeatherProvider(api_key="test-owm-key", mcp_client=mcp_client)
    provider._redis = broken_redis

    res = await provider.get_weather(query="Paris", tenant_id="tenant_a")
    assert res.degraded is False
    assert res.source == "openweather_mcp"
    assert "light rain" in res.text


@pytest.mark.asyncio
async def test_mcp_output_normalization():
    p = WeatherProvider()
    assert p._normalize_mcp_output("simple string") == "simple string"
    assert p._normalize_mcp_output({"content": "content text"}) == "content text"
    assert (
        p._normalize_mcp_output([{"text": "line 1"}, {"text": "line 2"}])
        == "line 1\nline 2"
    )
    assert p._normalize_mcp_output(None) == ""
