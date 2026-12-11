"""
AviationStack MCP Provider Adapter (P5-B02, P5-B12).
"""

from datetime import UTC, datetime, timedelta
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
        text = await self.provider._fetch_aviationstack_mcp(
            query=query,
            departure_city=departure_city,
            destination=destination,
        )
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="aviationstack_mcp",
            degraded=False,
            schema_version="1.0",
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name="AviationStack MCP",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
            is_stale=False,
            is_estimate=False,
        )
