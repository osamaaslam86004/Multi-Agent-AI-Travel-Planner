"""
DuckDuckGo MCP Hotel Provider Adapter (P5-B05, P5-B12).
"""

from typing import Any

from services.common.providers.registry import BaseProviderAdapter, HealthState
from services.common.schemas import ProviderResult


class DuckDuckGoMCPAdapter(BaseProviderAdapter):
    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "duckduckgo_mcp"

    @property
    def domain(self) -> str:
        return "hotel"

    @property
    def capabilities(self) -> list[str]:
        return ["hotel.search", "hotel.fallback_search"]

    async def validate_credentials(self) -> bool:
        return True

    async def health_check(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "domain": self.domain,
            "status": HealthState.HEALTHY.value,
            "capabilities": self.capabilities,
        }

    async def execute(self, **kwargs: Any) -> ProviderResult:
        location = kwargs.get("destination") or kwargs.get("query", "")
        text = await self.provider.mcp_breaker.call(
            self.provider._fetch_duckduckgo_mcp, location
        )
        return ProviderResult(
            text=text,
            source="duckduckgo_mcp",
            degraded=False,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name="DuckDuckGo MCP",
        )
