"""
AviationStack MCP Provider Adapter (P5-B02, P5-B12).
"""

from typing import Any

from services.common.providers.registry import (
    BaseProviderAdapter,
    HealthState,
)
from services.common.schemas import ProviderResult


class AviationStackMCPAdapter(BaseProviderAdapter):
    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "aviationstack_mcp"

    @property
    def domain(self) -> str:
        return "flight"

    @property
    def capabilities(self) -> list[str]:
        return ["flight.search", "flight.status", "flight.airport_info"]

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
        departure_city = kwargs.get("departure_city")
        destination = kwargs.get("destination")
        dates = kwargs.get("dates")
        tenant_id = kwargs.get("tenant_id", "default")
        res = await self.provider.search_flights(
            query=query,
            departure_city=departure_city,
            destination=destination,
            dates=dates,
            tenant_id=tenant_id,
        )
        res.domain = self.domain
        res.provider_id = self.provider_id
        res.provider_name = "AviationStack MCP"
        return res
