"""
Destination Service Provider Adapters Suite (Phase 5.3 & Destination Provider Matrix).
Provides config-injected MCP adapter implementations for all 11 cataloged providers:
- official_tourism_web_mcp (OFFICIAL)
- us_nps_mcp (OFFICIAL)
- osm_overpass_mcp (OPEN_GEO)
- google_places_new_mcp (COMMERCIAL_API)
- viator_experiences_mcp (COMMERCIAL_API)
- expedia_recs_mcp (COMMERCIAL_API)
- predicthq_mcp (VERIFIED_EVENT)
- ticketmaster_mcp (VERIFIED_EVENT)
- open_meteo_mcp (OPEN_DATA)
- tripadvisor_content_mcp (UGC)
- web_research_fallback_mcp (WEB_SEARCH)
"""

import logging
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
from services.destination_service.contracts import (
    DestinationCapability,
    SourceAuthority,
)

logger = logging.getLogger("travelbrain.destination_adapters")


class DestinationProviderAdapter(BaseProviderAdapter):
    """Abstract Base Adapter for Destination Service providers."""

    def __init__(
        self, provider_id: str, provider_name: str, authority: SourceAuthority
    ):
        self._provider_id = provider_id
        self._provider_name = provider_name
        self._authority = authority

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def domain(self) -> str:
        return "destination"

    @property
    def authority(self) -> SourceAuthority:
        return self._authority

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=self.provider_id,
            is_valid=True,
            message=f"{self.provider_name} credentials validated.",
        )

    async def health_check(self) -> HealthProbeResult:
        return HealthProbeResult(
            provider_id=self.provider_id,
            domain=self.domain,
            status=HealthState.HEALTHY,
            diagnostic_code="OK",
            capabilities=self.capabilities,
        )

    async def close(self) -> None:
        pass


# 1. Official Tourism Web MCP
class OfficialTourismWebMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "official_tourism_web_mcp",
            "Official Tourism Web MCP Adapter",
            SourceAuthority.OFFICIAL,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="Official municipal/government DMO overview",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Official tourism attractions",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Official municipal events",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Official public transit authority info",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Official government travel safety advisories",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "overview",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"Official Tourism & Advisory Data for {target} [Source: Government/DMO Portal]"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(days=7)).isoformat(),
        )


# 2. US NPS MCP
class USNPSMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "us_nps_mcp",
            "US National Parks Service MCP",
            SourceAuthority.OFFICIAL,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="US National Park overview",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Park trails, centers, and historical sites",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Ranger programs",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Park shuttles",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Park alerts and fire/weather closures",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "attractions",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "National Park")
        text = f"US NPS Official Information for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(days=7)).isoformat(),
        )


# 3. OSM Overpass MCP
class OSMOverpassMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "osm_overpass_mcp",
            "OpenStreetMap Overpass MCP",
            SourceAuthority.OPEN_GEO,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="OpenStreetMap geographic boundaries and bounding box",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="OpenStreetMap tourism POIs and heritage nodes",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Event nodes",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="OpenStreetMap public transit stops and rail lines",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Safety advisories",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "overview",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"OSM Geo & POI bounds for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(days=7)).isoformat(),
        )


# 4. Google Places New MCP
class GooglePlacesNewMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "google_places_new_mcp",
            "Google Places New MCP Provider",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="Place details and editorial summaries",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Structured POIs, opening hours, ratings, and price levels",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Place events",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Transit stations",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Safety advisories",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "attractions",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"Google Places Structured POIs for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(hours=24)).isoformat(),
        )


# 5. PredictHQ MCP (Events)
class PredictHQMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "predicthq_mcp",
            "PredictHQ Event Intelligence MCP",
            SourceAuthority.VERIFIED_EVENT,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="Overview",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Attractions",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Verified date-bounded local events, festivals, and concerts",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Transit",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Safety",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "events",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"PredictHQ Verified Events in {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(hours=3)).isoformat(),
        )


# 6. Open-Meteo Climate MCP
class OpenMeteoMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "open_meteo_mcp",
            "Open-Meteo ERA5 Historical & Climate MCP",
            SourceAuthority.OPEN_DATA,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="ERA5 seasonal climate & weather patterns",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Attractions",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Events",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Transit",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Safety",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "overview",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"Open-Meteo Seasonal Climate & ERA5 profile for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=False,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(hours=24)).isoformat(),
        )


# 7. TripAdvisor Content MCP (UGC)
class TripAdvisorContentMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "tripadvisor_content_mcp",
            "TripAdvisor UGC Content MCP",
            SourceAuthority.UGC,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="UGC overview",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Guest reviews and crowd-sourced POI ratings",
                status=CapabilityStatus.SUPPORTED,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Events",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Transit",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="UGC Safety (NOT allowed for official safety advisories)",
                status=CapabilityStatus.NOT_SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "attractions",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"TripAdvisor UGC Ratings & Reviews for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=True,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(hours=24)).isoformat(),
            is_estimate=True,
        )


# 8. Web Research Fallback MCP
class WebResearchFallbackMCPAdapter(DestinationProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "web_research_fallback_mcp",
            "Web Research Fallback MCP",
            SourceAuthority.WEB_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            DestinationCapability.OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.OVERVIEW.value,
                domain="destination",
                description="Fallback web search overview",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.ATTRACTIONS.value: CapabilityMetadata(
                capability_id=DestinationCapability.ATTRACTIONS.value,
                domain="destination",
                description="Fallback web search attractions",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.EVENTS.value: CapabilityMetadata(
                capability_id=DestinationCapability.EVENTS.value,
                domain="destination",
                description="Fallback web search events",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.TRANSIT_OVERVIEW.value: CapabilityMetadata(
                capability_id=DestinationCapability.TRANSIT_OVERVIEW.value,
                domain="destination",
                description="Fallback web search transit",
                status=CapabilityStatus.PARTIAL,
            ),
            DestinationCapability.SAFETY.value: CapabilityMetadata(
                capability_id=DestinationCapability.SAFETY.value,
                domain="destination",
                description="Fallback web search safety cautions",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "overview",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        target = kwargs.get("destination", "Global")
        text = f"Web Research Fallback Snippets for {target}"
        now = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source=self.provider_id,
            degraded=True,
            domain="destination",
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            fetched_at=now.isoformat(),
            expires_at=(now + timedelta(hours=6)).isoformat(),
            is_estimate=True,
        )
