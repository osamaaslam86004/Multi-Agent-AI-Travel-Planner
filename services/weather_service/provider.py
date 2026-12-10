"""
Weather Provider with OpenWeather API, Redis caching, and fallback resilience.
"""

import asyncio
import hashlib
import json
import logging
import os
from typing import Any

import httpx
import redis.asyncio as aioredis

from services.common.resilience import CircuitBreaker, resilient_execute
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.weather_service")
weather_breaker = CircuitBreaker("OpenWeatherBreaker", fail_max=4, reset_timeout=30.0)


class WeatherProvider:
    """Manages weather lookups, tenant-scoped caching, live OpenWeather API, and fallback."""

    def __init__(
        self,
        redis_url: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float | None = None,
    ):
        self._single_flight_locks: dict[str, asyncio.Lock] = {}
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/3")
        )
        self._api_key = api_key
        self._base_url = base_url
        self._http_client = http_client
        self._owns_http_client = False
        self._timeout_seconds = timeout_seconds
        self._redis: Any = None
        self._mcp_client: Any = None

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

    def _resolve_base_url(self) -> str:
        if self._base_url is not None:
            return self._base_url.rstrip("/")
        try:
            cfg_url = get_settings().mcp.openweather_base_url
            if cfg_url:
                return cfg_url.rstrip("/")
        except Exception:
            pass
        return os.getenv(
            "OPENWEATHER_BASE_URL", "https://api.openweathermap.org/data/2.5"
        ).rstrip("/")

    def _resolve_timeout(self) -> float:
        if self._timeout_seconds is not None:
            return float(self._timeout_seconds)
        try:
            return float(get_settings().mcp.mcp_timeout_seconds)
        except Exception:
            return 15.0

    async def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=self._resolve_timeout())
            self._owns_http_client = True
        return self._http_client

    async def get_redis(self) -> Any:
        if aioredis is None:
            return None
        if self._redis is None:
            self._redis = aioredis.from_url(
                self.redis_url,
                password=os.getenv("REDIS_PASSWORD", "") or None,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._redis

    async def close(self) -> None:
        if self._http_client is not None and self._owns_http_client:
            try:
                await self._http_client.aclose()
            except Exception as exc:
                logger.debug(f"Ignoring HTTP client close error: {exc}")
            self._http_client = None
            self._owns_http_client = False
        if self._redis is not None:
            try:
                await self._redis.close()
            except (
                aioredis.RedisError,
                ConnectionError,
                OSError,
                RuntimeError,
                AttributeError,
                ValueError,
            ) as exc:
                logger.debug(f"Ignoring Redis close error during shutdown: {exc}")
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
                        "Weather cache hit for key '%s' (tenant: %s)", cache_key, tenant_id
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
                    logger.warning("Weather cache re-read failed (%s): %s", cache_key, exc)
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
                    await redis.setex(cache_key, 21600, json.dumps(results.model_dump()))
                except Exception as exc:
                    logger.warning("Weather cache write failed (%s): %s", cache_key, exc)
            return results

    async def _fetch_live_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        api_key = self._resolve_api_key()
        if not api_key:
            raise RuntimeError("OpenWeather API key is not configured")
        if not city:
            raise ValueError("Destination or query city is required for weather lookup")
        client = await self._get_http_client()
        url = f"{self._resolve_base_url()}/weather"
        resp = await client.get(
            url,
            params={"q": city, "appid": api_key, "units": "metric"},
            timeout=self._resolve_timeout(),
        )
        resp.raise_for_status()
        payload = resp.json()
        main = payload.get("main") or {}
        weather_list = payload.get("weather") or []
        wind = payload.get("wind") or {}
        condition = (
            weather_list[0].get("description", "unknown")
            if weather_list and isinstance(weather_list[0], dict)
            else "unknown"
        )
        temp_c = main.get("temp")
        feels_like_c = main.get("feels_like")
        humidity = main.get("humidity")
        wind_mps = wind.get("speed")
        resolved_city = payload.get("name") or city
        date_note = f" (Dates: {dates})" if dates else ""
        text = (
            f"Weather Forecast for '{resolved_city}'{date_note}:\n"
            f"- Condition: {condition}\n"
            f"- Temperature: {temp_c}°C (feels like {feels_like_c}°C)\n"
            f"- Humidity: {humidity}%\n"
            f"- Wind Speed: {wind_mps} m/s"
        )
        return ProviderResult(text=text, source="openweather", degraded=False)

    async def _fallback_weather(
        self, city: str, dates: str | None = None
    ) -> ProviderResult:
        text = (
            f"Weather Forecast for '{city}':\n"
            f"- Status: Live weather data unavailable (degraded fallback).\n"
            f"- Note: Real-time weather forecast could not be retrieved from upstream providers."
        )
        return ProviderResult(text=text, source="fallback", degraded=True)
