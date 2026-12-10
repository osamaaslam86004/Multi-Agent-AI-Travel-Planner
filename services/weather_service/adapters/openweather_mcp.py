"""
OpenWeather MCP Adapter implementation for Weather Agent Service.
Uses OpenWeather MCP Server via stdio transport exclusively.
"""

import logging
from typing import Any

from services.common.providers.registry import BaseProviderAdapter
from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.weather_service.adapters.openweather_mcp")


class OpenWeatherMCPAdapter(BaseProviderAdapter):
    """Adapter wrapping WeatherProvider using OpenWeather MCP Server."""

    def __init__(self, provider: Any):
        super().__init__(
            provider_id="openweather_mcp",
            domain="weather",
            capabilities=["weather.search", "weather.forecast"],
        )
        self.provider = provider

    async def is_healthy(self) -> bool:
        """Check if provider and OpenWeather API key are configured."""
        try:
            key = self.provider._resolve_api_key()
            return bool(key)
        except Exception:
            return False

    async def search(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        **kwargs: Any,
    ) -> ProviderResult:
        """Execute weather lookup using OpenWeather MCP Server."""
        return await self.provider.get_weather(
            query=query,
            destination=destination,
            dates=dates,
            tenant_id=tenant_id,
        )

    async def close(self) -> None:
        """Close provider resources."""
        await self.provider.close()
