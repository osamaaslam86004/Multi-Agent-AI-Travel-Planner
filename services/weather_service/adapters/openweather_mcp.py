"""
OpenWeather MCP Provider Adapter (Step 1 & Step 2).
"""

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


class OpenWeatherMCPAdapter(BaseProviderAdapter):
    """OpenWeather MCP Provider Adapter with capability catalog and health probing (Step 1 & Step 2)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    @property
    def provider_id(self) -> str:
        return "openweather_mcp"

    @property
    def provider_name(self) -> str:
        return "OpenWeather MCP Provider"

    @property
    def domain(self) -> str:
        return "weather"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "weather.search": CapabilityMetadata(
                capability_id="weather.search",
                domain="weather",
                description="Live current weather lookup",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=["temperature", "condition", "humidity", "wind_speed"],
                supported_regions=["global"],
                cost_model="subscription",
                freshness_guarantee_seconds=21600,
            ),
            "weather.forecast": CapabilityMetadata(
                capability_id="weather.forecast",
                domain="weather",
                description="Multi-day weather forecast prediction",
                status=CapabilityStatus.SUPPORTED,
                required_inputs=["destination"],
                output_fields=[
                    "forecast_days",
                    "temperature_range",
                    "precipitation_chance",
                ],
                supported_regions=["global"],
                freshness_guarantee_seconds=21600,
            ),
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        key = self.provider._resolve_api_key()
        valid = bool(key)
        st = CredentialStatus.VALID if valid else CredentialStatus.NOT_CONFIGURED
        msg = (
            "OpenWeather API key configured"
            if valid
            else "OPENWEATHER_API_KEY is not configured"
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
        destination = kwargs.get("destination") or (
            getattr(request, "destination", None) if request else None
        )
        dates = kwargs.get("dates")
        tenant_id = context.tenant_id if context else kwargs.get("tenant_id", "default")

        res = await self.provider.get_weather(
            query=query,
            destination=destination,
            dates=dates,
            tenant_id=tenant_id,
        )
        res.domain = self.domain
        res.provider_id = self.provider_id
        res.provider_name = self.provider_name
        return res
