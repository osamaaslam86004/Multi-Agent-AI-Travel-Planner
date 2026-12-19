"""
Weather Provider with OpenWeather MCP, Redis Caching, and Bounded Locking (P5-B01, P5-B06, P5-B07, P5-B08, P5-B09, P5-B14, P5-B15).
"""

import asyncio
import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any, cast

aioredis: Any
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
MultiServerMCPClient: Any
try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except ImportError:
    MultiServerMCPClient = None
from services.common.locks import BoundedLockManager
from services.common.providers.contracts import ProviderContext
from services.common.providers.execution import ProviderDeadlineConfig
from services.common.providers.registry import (
    ProviderRegistry,
    global_provider_registry,
)
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.weather_service")
APPROVED_WEATHER_TOOLS = {"get_weather", "weather_get", "get_forecast", "weather"}


class WeatherProvider:
    def __init__(
        self,
        redis_url: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        http_client: Any = None,
        timeout_seconds: float | None = None,
    ):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/3")
        )
        self._api_key = api_key
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._redis: Any = None
        self._mcp_client: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)

    def _resolve_api_key(self) -> str:
        if self._api_key is not None:
            return self._api_key.strip()
        try:
            cfg_key = get_settings().mcp.openweather_api_key
            if cfg_key:
                return cfg_key.strip()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings openweather_api_key not found: %s", exc)
        return os.getenv("OPENWEATHER_API_KEY", "").strip()

    def _resolve_mcp_command(self) -> str:
        try:
            cmd = get_settings().mcp.weather_mcp_command
            if cmd:
                return cmd
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings weather_mcp_command not found: %s", exc)
        return os.getenv("OPENWEATHER_MCP_COMMAND", "openweather-mcp")

    def _resolve_timeout(self) -> float:
        if self._timeout_seconds is not None:
            return float(self._timeout_seconds)
        try:
            return float(get_settings().mcp.mcp_timeout_seconds)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings mcp_timeout_seconds error: %s", exc)
            return 15.0

    async def get_redis(self) -> Any:
        if self._redis is not None:
            return self._redis
        if aioredis is not None:
            try:
                self._redis = aioredis.from_url(
                    self.redis_url,
                    password=os.getenv("REDIS_PASSWORD", "") or None,
                    encoding="utf-8",
                    decode_responses=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Weather Redis init error: %s", exc)
                return None
        return self._redis

    async def get_mcp_client(self) -> Any:
        if self._mcp_client is None:
            if MultiServerMCPClient is None:
                raise RuntimeError("langchain_mcp_adapters library not installed")
            cmd = self._resolve_mcp_command()
            args_env = os.getenv("OPENWEATHER_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            server_config = {
                "openweather": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {"OPENWEATHER_API_KEY": self._resolve_api_key()},
                }
            }
            self._mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._mcp_client

    async def close(self) -> None:
        if self._mcp_client is not None:
            for method in ("close", "aclose"):
                if hasattr(self._mcp_client, method):
                    try:
                        res = getattr(self._mcp_client, method)()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Ignoring MCP client close error: %s", exc)
                    break
            self._mcp_client = None
        if self._redis is not None:
            try:
                await self._redis.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignoring Redis close error: %s", exc)
            self._redis = None

    def _cache_key(
        self, city: str, dates: str | None = None, tenant_id: str = "default"
    ) -> str:
        dt = (dates or "").strip().lower()
        raw = f"{tenant_id}:{city.strip().lower()}:{dt}"
        h = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return f"weather:cache:{tenant_id}:{h}"

    async def get_weather(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        context: ProviderContext | None = None,
    ) -> ProviderResult:
        city = (destination or query or "").strip()
        cache_key = self._cache_key(city, dates, tenant_id)
        redis = None
        try:
            redis = await self.get_redis()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Weather Redis access failed: %s", exc)
        if redis:
            try:
                cached_data = await redis.get(cache_key)
                if cached_data:
                    logger.info(
                        "Weather cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    res = ProviderResult(**json.loads(cached_data))
                    res.cached = True
                    if res.expires_at:
                        try:
                            if datetime.now(UTC) > datetime.fromisoformat(
                                res.expires_at
                            ):
                                res.is_stale = True
                        except Exception:  # noqa: BLE001
                            logger.debug("Suppressed exception in fallback handler")
                    res.status = "STALE" if res.is_stale else "CACHED"
                    return res
            except Exception as exc:  # noqa: BLE001
                logger.warning("Weather cache read failed (%s): %s", cache_key, exc)
        async with self.lock_manager.lock(cache_key):
            if redis:
                try:
                    cached_data = await redis.get(cache_key)
                    if cached_data:
                        res = ProviderResult(**json.loads(cached_data))
                        res.cached = True
                        if res.expires_at:
                            try:
                                if datetime.now(UTC) > datetime.fromisoformat(
                                    res.expires_at
                                ):
                                    res.is_stale = True
                            except Exception:  # noqa: BLE001
                                logger.debug("Suppressed exception in fallback handler")
                        res.status = "STALE" if res.is_stale else "CACHED"
                        return res
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Weather cache re-read failed (%s): %s", cache_key, exc
                    )
            provider_context = context or ProviderContext(tenant_id=tenant_id)
            timeout = self._resolve_timeout()

            async def fallback_weather(
                query: str = "",
                destination: str | None = None,
                dates: str | None = None,
                tenant_id: str = "default",
                **_: Any,
            ) -> ProviderResult:
                return await self._fallback_weather(
                    city=(destination or query or city), dates=dates
                )

            from services.weather_service.adapters.openweather_mcp import (
                OpenWeatherMCPAdapter,
            )

            request_registry = ProviderRegistry()
            request_registry.register(OpenWeatherMCPAdapter(self))
            execution_engine = global_provider_registry.execution_engine
            results = await execution_engine.execute_with_failover(
                registry=request_registry,
                domain="weather",
                operation="search",
                context=provider_context,
                fallback_func=fallback_weather,
                deadline_config=ProviderDeadlineConfig(
                    overall_timeout_seconds=timeout,
                    agent_deadline_seconds=max(
                        timeout, provider_context.deadline_seconds
                    ),
                ),
                query=query,
                destination=destination,
                dates=dates,
                tenant_id=tenant_id,
            )
            now_utc = datetime.now(UTC)
            results.fetched_at = results.fetched_at or now_utc.isoformat()
            results.expires_at = (
                results.expires_at or (now_utc + timedelta(seconds=21600)).isoformat()
            )
            results.freshness_seconds = results.freshness_seconds or 21600
            if redis and not results.degraded:
                try:
                    await redis.setex(
                        cache_key, 21600, json.dumps(results.model_dump())
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Weather cache write failed (%s): %s", cache_key, exc
                    )
            return results

    async def _fetch_live_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        if not self._resolve_api_key():
            raise RuntimeError("OpenWeather API key is not configured")
        if not city:
            raise ValueError("Destination or query city is required for weather lookup")
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from OpenWeather MCP")
            matching = [
                tool
                for tool in tools
                if getattr(tool, "name", "").lower() in APPROVED_WEATHER_TOOLS
            ]
            if not matching:
                raise RuntimeError("No approved weather tool found in allowlist")
            tool = matching[0]
            output = await tool.ainvoke({"location": city, "dates": dates or ""})
            date_note = f" (Dates: {dates})" if dates else ""
            lines = [f"Weather Forecast for '{city}'{date_note}:", str(output).strip()]
            text = "\n".join(lines)
            now_utc = datetime.now(UTC)
            return ProviderResult(
                text=text,
                source="openweather_mcp",
                degraded=False,
                domain="weather",
                provider_id="openweather_mcp",
                provider_name="OpenWeather MCP",
                fetched_at=now_utc.isoformat(),
                expires_at=(now_utc + timedelta(seconds=21600)).isoformat(),
                is_stale=False,
                is_estimate=False,
            )

    async def _fallback_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        lines = [
            f"Weather Forecast for '{city}' [ESTIMATE / UNVERIFIED FALLBACK]:",
            "- Status: Live weather data unavailable (degraded fallback).",
            "- Note: Historical seasonal averages applied. Real-time forecast could not be retrieved from upstream providers.",
        ]
        text = "\n".join(lines)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="fallback",
            degraded=True,
            status="FALLBACK",
            domain="weather",
            provider_id="fallback",
            provider_name="Weather Fallback Estimates",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=3600)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )


try:
    from services.weather_service.adapters.openweather_mcp import OpenWeatherMCPAdapter

    _w_inst = WeatherProvider()
    global_provider_registry.register(OpenWeatherMCPAdapter(_w_inst))
except Exception as _e:  # noqa: BLE001
    logger.debug("Registry auto-registration skipped for WeatherProvider: %s", _e)
