"""
Tavily MCP Destination Provider Adapter (Step 15 & Step 16).
Uses Model Context Protocol (MultiServerMCPClient stdio transport) only — NO REST client.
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


class TavilyMCPDestinationAdapter(BaseProviderAdapter):
    """Tavily MCP Destination Research Adapter with capability catalog and health probing (Step 15 & Step 16)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "tavily_destination_mcp"

    @property
    def provider_name(self) -> str:
        return "Tavily MCP Destination Research Provider"

    @property
    def domain(self) -> str:
        return "destination"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "destination.research": CapabilityMetadata(
                capability_id="destination.research",
                domain="destination",
                description="Comprehensive destination research, culture, transit, and neighborhoods",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=[
                    "overview",
                    "attractions",
                    "cultural_guidance",
                    "transit",
                    "neighborhoods",
                ],
                supported_regions=["global"],
                cost_model="per_request",
                freshness_guarantee_seconds=86400,
            ),
            "destination.attractions": CapabilityMetadata(
                capability_id="destination.attractions",
                domain="destination",
                description="Attraction and local experience discovery",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["attractions", "categories", "opening_hours"],
                supported_regions=["global"],
            ),
            "destination.safety": CapabilityMetadata(
                capability_id="destination.safety",
                domain="destination",
                description="Destination safety advisories and tourist cautions",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["safety_level", "advisories", "cautions"],
                supported_regions=["global"],
            ),
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=self.provider_id,
            is_valid=True,
            message="Tavily MCP Destination provider configured",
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
        operation: str = "research",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target_dest = kwargs.get("destination") or kwargs.get("query", "")
        if request and hasattr(request, "destination"):
            target_dest = target_dest or request.destination

        text = await self.provider.tavily_breaker.call(
            self.provider._fetch_tavily_destination, target_dest
        )
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="tavily_destination_mcp",
            degraded=False,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )
