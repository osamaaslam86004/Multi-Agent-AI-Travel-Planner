"""
Weather Provider with OpenWeather MCP server integration, Redis caching, single-flight locking, and fallback resilience.
"""

import asyncio
import hashlib
import json
import logging
import os
from typing import Any, cast

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None

try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except ImportError:
    MultiServerMCPClient = None

from services.common.resilience import CircuitBreaker, resilient_execute
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.weather_service")

OPENWEATHER_MCP_COMMAND = os.getenv("OPENWEATHER_MCP_COMMAND", "openweather-mcp")
weather_breaker = CircuitBreaker("OpenWeatherBreaker", fail_max=4, reset_timeout=30.0)
weather_mcp_breaker = CircuitBreaker(
    "OpenWeatherMCPBreaker", fail_max=3, reset_timeout=20.0
)

APPROVED_WEATHER_TOOLS = {
    "get_weather",
    "weather_get",
    "get_forecast",
    "weather_forecast",
    "openweather_get",
    "get_current_weather",
    "openweather_weather",
    "search_weather",
}


class WeatherProvider:
    """Manages weather lookups, tenant-scoped caching, OpenWeather MCP server integration, and fallback."""

    def __init__(
        self,
        redis_url: str | None = None,
        api_key: str | None = None,
        mcp_command: str | None = None,
        mcp_client: Any = None,
        timeout_seconds: float | None = None,
    ):
        self._single_flight_locks: dict[str, asyncio.Lock] = {}
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/3")
        )
        self._api_key = api_key
        self._mcp_command = mcp_command
        self._mcp_client = mcp_client
        self._owns_mcp_client = False
        self._timeout_seconds = timeout_seconds
        self._redis: Any = None

    def _resolve_api_key(self) -> str:
        if self._api_key is not None:
            return self._api_key.strip()
        try:
            cfg_key = get_settings().mcp.openweather_api_key
            if cfg_key:
                return cfg_key.strip()
        except Exception:
            pass
        return os.getenv("OPENWEATHER_API_KEY", "").strip()

    def _resolve_mcp_command(self) -> str:
        if self._mcp_command is not None:
            return self._mcp_command.strip()
        try:
            cfg_cmd = get_settings().mcp.weather_mcp_command
            if cfg_cmd:
                return cfg_cmd.strip()
        except Exception:
            pass
        return OPENWEATHER_MCP_COMMAND

    def _resolve_timeout(self) -> float:
        if self._timeout_seconds is not None:
            return float(self._timeout_seconds)
        try:
            return float(get_settings().mcp.mcp_timeout_seconds)
        except Exception:
            return 15.0

    async def get_mcp_client(self) -> Any:
        if self._mcp_client is not None:
            return self._mcp_client
        if MultiServerMCPClient is None:
            raise RuntimeError("langchain_mcp_adapters library not installed")
        cmd = self._resolve_mcp_command()
        args_env = os.getenv("OPENWEATHER_MCP_ARGS", "")
        args = args_env.split() if args_env else []
        api_key = self._resolve_api_key()
        server_config = {
            "openweather": {
                "command": cmd,
                "args": args,
                "transport": "stdio",
                "env": {"OPENWEATHER_API_KEY": api_key},
            }
        }
        self._mcp_client = MultiServerMCPClient(cast(Any, server_config))
        self._owns_mcp_client = True
        return self._mcp_client

    async def get_redis(self) -> Any:
        if self._redis is not None:
            return self._redis
        if aioredis is None:
            return None
        self._redis = aioredis.from_url(
            self.redis_url,
            password=os.getenv("REDIS_PASSWORD", "") or None,
            encoding="utf-8",
            decode_responses=True,
        )
        return self._redis

    async def close(self) -> None:
        if self._mcp_client is not None and self._owns_mcp_client:
            for method in ("close", "aclose"):
                if hasattr(self._mcp_client, method):
                    try:
                        res = getattr(self._mcp_client, method)()
                        if asyncio.iscoroutine(res):
                            await res
                    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
                        logger.warning("Error closing Weather MCP client: %s", exc)
                    break
            self._mcp_client = None
            self._owns_mcp_client = False
        if self._redis is not None:
            try:
                await self._redis.close()
            except (
                ConnectionError,
                OSError,
                RuntimeError,
                AttributeError,
                ValueError,
            ) as exc:
                logger.debug("Ignoring Redis close error during shutdown: %s", exc)
            self._redis = None

    def _cache_key(
        self, city: str, dates: str | None = None, tenant_id: str = "default"
    ) -> str:
        dt = (dates or "").strip().lower()
        raw = f"{tenant_id}:{city.strip().lower()}:{dt}"
        h = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return f"weather:cache:{tenant_id}:{h}"

    @staticmethod
    def _tool_fields(tool: Any) -> dict[str, Any]:
        schema = getattr(tool, "args_schema", None)
        if not schema:
            return {}
        return (
            getattr(schema, "model_fields", None)
            or getattr(schema, "__fields__", None)
            or {}
        )

    @staticmethod
    def _build_weather_tool_args(
        tool: Any, city: str, dates: str | None = None
    ) -> dict[str, Any]:
        fields = WeatherProvider._tool_fields(tool)
        if not fields:
            return {"q": city}
        args: dict[str, Any] = {}
        city_fields = (
            "q",
            "city",
            "location",
            "destination",
            "query",
            "search",
            "place",
        )
        for field in city_fields:
            if field in fields:
                args[field] = city
                break
        if "dates" in fields and dates:
            args["dates"] = dates
        return args if args else {"q": city}

    @staticmethod
    def _normalize_mcp_output(output: Any) -> str:
        if output is None:
            return ""
        if isinstance(output, str):
            return output.strip()
        if isinstance(output, (int, float, bool)):
            return str(output)
        if isinstance(output, dict):
            for key in ("text", "content", "result", "data", "output"):
                if key in output:
                    normalized = WeatherProvider._normalize_mcp_output(output[key])
                    if normalized:
                        return normalized
            return json.dumps(output, ensure_ascii=False, default=str)
        if isinstance(output, list):
            parts = [WeatherProvider._normalize_mcp_output(item) for item in output]
            return "\n".join(part for part in parts if part)
        if hasattr(output, "content"):
            return WeatherProvider._normalize_mcp_output(output.content)
        if hasattr(output, "text"):
            return WeatherProvider._normalize_mcp_output(output.text)
        return str(output)

    async def get_weather(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
    ) -> ProviderResult:
        city = (destination or query or "").strip()
        redis = None
        try:
            redis = await self.get_redis()
        except Exception as exc:
            logger.debug("Weather Redis init skipped: %s", exc)
        cache_key = self._cache_key(city, dates, tenant_id)
        if redis:
            try:
                cached_data = await redis.get(cache_key)
                if cached_data:
                    logger.info(
                        "Weather cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    return ProviderResult(**json.loads(cached_data))
            except Exception as exc:
                logger.warning("Weather cache read failed (%s): %s", cache_key, exc)
        if cache_key not in self._single_flight_locks:
            self._single_flight_locks[cache_key] = asyncio.Lock()
        async with self._single_flight_locks[cache_key]:
            if redis:
                try:
                    cached_data = await redis.get(cache_key)
                    if cached_data:
                        return ProviderResult(**json.loads(cached_data))
                except Exception as exc:
                    logger.warning(
                        "Weather cache re-read failed (%s): %s", cache_key, exc
                    )
            if not self._resolve_api_key():
                logger.info(
                    "OPENWEATHER_API_KEY not configured; returning degraded fallback for '%s'.",
                    city,
                )
                return await self._fallback_weather(city=city, dates=dates)
            results: ProviderResult = await resilient_execute(
                breaker=weather_breaker,
                primary_func=self._fetch_live_weather,
                fallback_func=self._fallback_weather,
                city=city,
                dates=dates,
            )
            if redis and not results.degraded:
                try:
                    await redis.setex(
                        cache_key, 21600, json.dumps(results.model_dump())
                    )
                except Exception as exc:
                    logger.warning(
                        "Weather cache write failed (%s): %s", cache_key, exc
                    )
            return results

    async def _fetch_live_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        api_key = self._resolve_api_key()
        if not api_key:
            raise RuntimeError("OpenWeather API key is not configured")
        if not city:
            raise ValueError("Destination or query city is required for weather lookup")

        async with asyncio.timeout(self._resolve_timeout()):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from OpenWeather MCP server")

            matching = [
                tool
                for tool in tools
                if getattr(tool, "name", "").lower() in APPROVED_WEATHER_TOOLS
            ]
            tool = matching[0] if matching else tools[0]
            args = self._build_weather_tool_args(tool, city, dates)
            output = await tool.ainvoke(args)
            normalized = self._normalize_mcp_output(output)
            if not normalized:
                raise RuntimeError(
                    f"MCP tool '{getattr(tool, 'name', '')}' returned empty output"
                )

            return ProviderResult(
                text=normalized, source="openweather_mcp", degraded=False
            )

    async def _fallback_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        text = (
            f"Weather Forecast for '{city}':\n"
            f"- Status: Live weather data unavailable (degraded fallback).\n"
            f"- Note: Real-time weather forecast could not be retrieved from upstream providers."
        )
        return ProviderResult(text=text, source="fallback", degraded=True)
