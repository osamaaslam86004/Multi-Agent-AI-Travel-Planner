"""
OpenWeather MCP Provider Adapter (P5-B01, P5-B12).
"""

from typing import Any

from services.common.providers.registry import BaseProviderAdapter, HealthState
from services.common.schemas import ProviderResult


class OpenWeatherMCPAdapter(BaseProviderAdapter):
    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "openweather_mcp"

    @property
    def domain(self) -> str:
        return "weather"

    @property
    def capabilities(self) -> list[str]:
        return ["weather.search", "weather.forecast"]

    async def validate_credentials(self) -> bool:
        return bool(self.provider._resolve_api_key())

    async def health_check(self) -> dict[str, Any]:
        valid = await self.validate_credentials()
        return {
            "provider_id": self.provider_id,
            "domain": self.domain,
            "status": HealthState.HEALTHY.value
            if valid
            else HealthState.UNHEALTHY.value,
            "capabilities": self.capabilities,
        }

    async def execute(self, **kwargs: Any) -> ProviderResult:
        query = kwargs.get("query", "")
        destination = kwargs.get("destination")
        dates = kwargs.get("dates")
        tenant_id = kwargs.get("tenant_id", "default")
        res = await self.provider.get_weather(
            query=query,
            destination=destination,
            dates=dates,
            tenant_id=tenant_id,
        )
        res.domain = self.domain
        res.provider_id = self.provider_id
        res.provider_name = "OpenWeather MCP"
        return res
