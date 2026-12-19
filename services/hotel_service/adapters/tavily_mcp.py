"""
Tavily MCP Hotel Provider Adapter (Step 1 & Step 2).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    HealthProbeResult,
    HealthState,
    ProviderContext,
)
from services.common.schemas import ProviderResult


class TavilyMCPAdapter(BaseProviderAdapter):
    """Tavily MCP Hotel Provider Adapter with capability catalog and health probing (Step 1 & Step 2)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "tavily_mcp"

    @property
    def priority(self) -> float:
        return 100.0

    @property
    def provider_name(self) -> str:
        return "Tavily MCP Hotel Provider"

    @property
    def domain(self) -> str:
        return "hotel"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "hotel.search": CapabilityMetadata(
                capability_id="hotel.search",
                domain="hotel",
                description="Live accommodation search and pricing discovery",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["hotels", "prices", "ratings", "amenities"],
                supported_regions=["global"],
                cost_model="per_request",
                freshness_guarantee_seconds=43200,
            ),
            "hotel.recommendations": CapabilityMetadata(
                capability_id="hotel.recommendations",
                domain="hotel",
                description="AI-curated hotel and resort recommendations",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["recommendations", "curated_highlights"],
                supported_regions=["global"],
            ),
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=self.provider_id,
            is_valid=True,
            message="Tavily provider configured",
        )

    async def health_check(self) -> HealthProbeResult:
        return HealthProbeResult(
            provider_id=self.provider_id,
            domain=self.domain,
            status=HealthState.HEALTHY,
            diagnostic_code="OK",
            capabilities=self.capabilities,
        )

    async def execute(
        self,
        operation: str = "search",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        location = kwargs.get("destination") or kwargs.get("query", "")
        if request and hasattr(request, "destination"):
            location = location or request.destination
        text = await self.provider._fetch_tavily_hotels(location)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="tavily_mcp",
            degraded=False,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=43200)).isoformat(),
            is_stale=False,
            is_estimate=True,  # Discovery search snippets are estimated
        )
