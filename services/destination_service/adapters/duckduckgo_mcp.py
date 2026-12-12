"""
DuckDuckGo MCP Destination Provider Adapter (Step 15 & Step 16).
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


class DuckDuckGoMCPDestinationAdapter(BaseProviderAdapter):
    """DuckDuckGo MCP Destination Provider Adapter for fallback search (Step 15 & Step 16)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "duckduckgo_destination_mcp"

    @property
    def provider_name(self) -> str:
        return "DuckDuckGo MCP Destination Provider"

    @property
    def domain(self) -> str:
        return "destination"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "destination.research": CapabilityMetadata(
                capability_id="destination.research",
                domain="destination",
                description="DuckDuckGo MCP destination search discovery",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["overview", "attractions", "transit"],
                supported_regions=["global"],
            ),
            "destination.fallback_search": CapabilityMetadata(
                capability_id="destination.fallback_search",
                domain="destination",
                description="Fallback web search for destination background info",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
            ),
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=self.provider_id,
            is_valid=True,
            message="DuckDuckGo MCP Destination provider ready",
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

        text = await self.provider.mcp_breaker.call(
            self.provider._fetch_duckduckgo_mcp, target_dest
        )
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="duckduckgo_destination_mcp",
            degraded=False,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )
