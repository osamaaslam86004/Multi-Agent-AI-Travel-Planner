"""
AviationStack MCP Provider Adapter (Step 1 & Step 2).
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


class AviationStackMCPAdapter(BaseProviderAdapter):
    """AviationStack MCP Provider Adapter with capability catalog and health probing (Step 1 & Step 2)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "aviationstack_mcp"

    @property
    def provider_name(self) -> str:
        return "AviationStack MCP Provider"

    @property
    def domain(self) -> str:
        return "flight"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "flight.search": CapabilityMetadata(
                capability_id="flight.search",
                domain="flight",
                description="Real-time flight schedule and fare search",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["flights", "airlines", "schedules", "status"],
                supported_regions=["global"],
                cost_model="subscription",
                freshness_guarantee_seconds=86400,
            ),
            "flight.status": CapabilityMetadata(
                capability_id="flight.status",
                domain="flight",
                description="Live flight status tracking",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["flight_number"],
                output_fields=["status", "delay_minutes", "terminal", "gate"],
                supported_regions=["global"],
            ),
            "flight.airport_info": CapabilityMetadata(
                capability_id="flight.airport_info",
                domain="flight",
                description="Airport details and IATA lookup",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["airport_code"],
                output_fields=["name", "city", "country", "timezone"],
            ),
            "flight.airline_info": CapabilityMetadata(
                capability_id="flight.airline_info",
                domain="flight",
                description="Airline fleet and contact information",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["airline_code"],
                output_fields=["name", "callsign", "country"],
            ),
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        key = self.provider._resolve_api_key()
        valid = bool(key)
        st = CredentialStatus.VALID if valid else CredentialStatus.NOT_CONFIGURED
        msg = (
            "AviationStack API key is configured"
            if valid
            else "AVIATIONSTACK_API_KEY is not configured"
        )
        return CredentialValidationResult(
            status=st,
            provider_id=self.provider_id,
            is_valid=valid,
            message=msg,
        )

    async def health_check(self) -> HealthProbeResult:
        cred = await self.validate_credentials()
        st = HealthState.HEALTHY if cred.is_valid else HealthState.UNHEALTHY
        return HealthProbeResult(
            provider_id=self.provider_id,
            domain=self.domain,
            status=st,
            diagnostic_code="OK" if cred.is_valid else "API_KEY_MISSING",
            capabilities=self.capabilities,
        )

    async def execute(
        self,
        operation: str = "search",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        query = kwargs.get("query", "")
        if request and hasattr(request, "destination"):
            query = query or request.destination
        departure_city = kwargs.get("departure_city")
        destination = kwargs.get("destination") or (
            getattr(request, "destination", None) if request else None
        )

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
            provider_name=self.provider_name,
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
            is_stale=False,
            is_estimate=False,
        )
