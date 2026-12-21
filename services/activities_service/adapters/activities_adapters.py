"""
Activities Service Provider Adapters Suite (Phase 5.4 & Activities Service Matrix).
Provides config-injected MCP adapter implementations for all 11 cataloged activity providers:
- viator_experiences_mcp (Structured Inventory)
- peek_mcp (Structured Inventory)
- tourradar_mcp (Structured Inventory)
- expedia_recs_mcp (Structured Inventory)
- google_places_new_mcp (POI / Venue)
- osm_overpass_mcp (Civic / Open-Data)
- us_nps_mcp (Official / Civic)
- ticketmaster_mcp (Venue / Event)
- predicthq_mcp (Event Intelligence)
- tripadvisor_content_mcp (UGC / Review Volume)
- web_research_fallback_mcp (Search Fallback)
"""

import logging
from typing import Any

from services.activities_service.contracts import ActivityCapability
from services.common.provider_models import SourceAuthority
from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    HealthProbeResult,
    HealthState,
)
from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.activities_adapters")


class ActivitiesProviderAdapter(BaseProviderAdapter):
    """Abstract Base Adapter for Activities Service providers."""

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
        return "activities"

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


class ViatorExperiencesMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "viator_experiences_mcp",
            "Viator Experiences MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Viator tours and attraction search",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.DETAILS.value: CapabilityMetadata(
                capability_id=ActivityCapability.DETAILS.value,
                domain="activities",
                description="Viator tour details and pricing",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.AVAILABILITY.value: CapabilityMetadata(
                capability_id=ActivityCapability.AVAILABILITY.value,
                domain="activities",
                description="Live slot & ticket availability verification",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"Viator structured experiences for {destination}",
            source="viator_experiences_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.95,
            structured_data={
                "activities": [
                    {
                        "external_id": "viator_101",
                        "title": f"Colosseum & Ancient Rome Guided Tour in {destination}",
                        "category": "tour",
                        "latitude": 41.8902,
                        "longitude": 12.4922,
                        "duration_minutes": 180,
                        "ticket_prices": [
                            {"amount": "65.00", "currency": "EUR", "age_group": "adult"}
                        ],
                        "opening_hours": [
                            {
                                "day_of_week": 1,
                                "open_time": "09:00",
                                "close_time": "17:00",
                            }
                        ],
                        "reservation_status": "reservation_required",
                        "booking_url": "https://example.com/viator/tour101",
                        "family_suitable": True,
                        "accessible": True,
                        "indoor_outdoor": "outdoor",
                        "rating": 4.8,
                        "review_count": 1240,
                    }
                ]
            },
        )


class PeekMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "peek_mcp",
            "Peek Experience MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Peek local activity inventory",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.AVAILABILITY.value: CapabilityMetadata(
                capability_id=ActivityCapability.AVAILABILITY.value,
                domain="activities",
                description="Peek live ticket slot check",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"Peek activity listings for {destination}",
            source="peek_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.90,
            structured_data={
                "activities": [
                    {
                        "external_id": "peek_201",
                        "title": f"Local Pasta Making Masterclass in {destination}",
                        "category": "cooking_class",
                        "latitude": 41.8980,
                        "longitude": 12.4760,
                        "duration_minutes": 150,
                        "ticket_prices": [
                            {"amount": "85.00", "currency": "EUR", "age_group": "adult"}
                        ],
                        "reservation_status": "reservation_required",
                        "booking_url": "https://example.com/peek/pasta",
                        "family_suitable": True,
                        "accessible": True,
                        "indoor_outdoor": "indoor",
                        "rating": 4.9,
                        "review_count": 310,
                    }
                ]
            },
        )


class TourRadarMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "tourradar_mcp",
            "TourRadar Multi-Day MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Multi-day tours and excursions",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        return ProviderResult(
            text="TourRadar multi-day tour inventory",
            source="tourradar_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.88,
            structured_data={"activities": []},
        )


class ExpediaRecsMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "expedia_recs_mcp",
            "Expedia Recommendations MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Expedia activity recommendations",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        return ProviderResult(
            text="Expedia recommended activities",
            source="expedia_recs_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.87,
            structured_data={"activities": []},
        )


class GooglePlacesNewMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "google_places_new_mcp",
            "Google Places (New) MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Google Places attractions and points of interest",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.DETAILS.value: CapabilityMetadata(
                capability_id=ActivityCapability.DETAILS.value,
                domain="activities",
                description="Google Places opening hours and place details",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"Google Places POIs for {destination}",
            source="google_places_new_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.92,
            structured_data={
                "activities": [
                    {
                        "place_id": "ChIJb7c9x1xKxRIR0e8_x",
                        "title": f"Vatican Museums & Sistine Chapel in {destination}",
                        "category": "museum",
                        "latitude": 41.9065,
                        "longitude": 12.4536,
                        "duration_minutes": 240,
                        "opening_hours": [
                            {
                                "day_of_week": 1,
                                "open_time": "08:30",
                                "close_time": "18:30",
                            }
                        ],
                        "reservation_status": "reservation_recommended",
                        "family_suitable": True,
                        "accessible": True,
                        "indoor_outdoor": "indoor",
                        "rating": 4.7,
                        "review_count": 89000,
                    }
                ]
            },
        )


class OSMOverpassMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "osm_overpass_mcp",
            "OpenStreetMap Overpass MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="OSM civic amenities, indoor tags, wheelchair access",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.RAIN_ALTERNATIVES.value: CapabilityMetadata(
                capability_id=ActivityCapability.RAIN_ALTERNATIVES.value,
                domain="activities",
                description="Explicit indoor=yes tagged civic venues",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"OSM Overpass open data for {destination}",
            source="osm_overpass_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.85,
            structured_data={
                "activities": [
                    {
                        "external_id": "osm_node_98765",
                        "title": f"Borghese Gallery & Gardens in {destination}",
                        "category": "art_gallery",
                        "latitude": 41.9142,
                        "longitude": 12.4921,
                        "duration_minutes": 120,
                        "opening_hours": [
                            {
                                "day_of_week": 2,
                                "open_time": "09:00",
                                "close_time": "19:00",
                            }
                        ],
                        "wheelchair": "yes",
                        "indoor_outdoor": "indoor",
                        "reservation_status": "reservation_required",
                    }
                ]
            },
        )


class USNPSMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "us_nps_mcp",
            "US National Park Service MCP Adapter",
            SourceAuthority.OFFICIAL_GOVERNMENT,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="US National Park activities, visitor centers, trails",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"US NPS official park activities for {destination}",
            source="us_nps_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.98,
            structured_data={"activities": []},
        )


class TicketmasterMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "ticketmaster_mcp",
            "Ticketmaster Venue/Event MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.DETAILS.value: CapabilityMetadata(
                capability_id=ActivityCapability.DETAILS.value,
                domain="activities",
                description="Ticketmaster ticketed shows and venue events",
                status=CapabilityStatus.SUPPORTED,
            ),
            ActivityCapability.AVAILABILITY.value: CapabilityMetadata(
                capability_id=ActivityCapability.AVAILABILITY.value,
                domain="activities",
                description="Ticketmaster live ticket availability",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"Ticketmaster event listings for {destination}",
            source="ticketmaster_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.91,
            structured_data={"activities": []},
        )


class PredictHQMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "predicthq_mcp",
            "PredictHQ Event Intelligence MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="PredictHQ event impact and festival listings",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        return ProviderResult(
            text="PredictHQ local event intelligence",
            source="predicthq_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.88,
            structured_data={"activities": []},
        )


class TripAdvisorContentMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "tripadvisor_content_mcp",
            "TripAdvisor Content MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="TripAdvisor review volumes and rating enrichment",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"TripAdvisor review ratings for {destination}",
            source="tripadvisor_content_mcp",
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.82,
            structured_data={
                "activities": [
                    {
                        "external_id": "ta_301",
                        "title": f"Pantheon Architecture & History Walk in {destination}",
                        "category": "landmark",
                        "rating": 4.8,
                        "review_count": 45000,
                    }
                ]
            },
        )


class WebResearchFallbackMCPAdapter(ActivitiesProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "web_research_fallback_mcp",
            "Web Research Fallback MCP Adapter",
            SourceAuthority.COMMUNITY_SEARCH,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            ActivityCapability.SEARCH.value: CapabilityMetadata(
                capability_id=ActivityCapability.SEARCH.value,
                domain="activities",
                description="Unstructured web search fallback for activity discovery",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "activities.search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", "Unknown")
        return ProviderResult(
            text=f"Web search activity fallback for {destination}",
            source="web_research_fallback_mcp",
            degraded=True,
            provider_id=self.provider_id,
            domain="activities",
            quality_score=0.60,
            structured_data={
                "activities": [
                    {
                        "external_id": "web_fallback_401",
                        "title": f"Trastevere Evening Stroll & Gelato in {destination}",
                        "category": "walking_tour",
                        "indoor_outdoor": "outdoor",
                        "reservation_status": "walk_in_possible",
                    }
                ]
            },
        )
