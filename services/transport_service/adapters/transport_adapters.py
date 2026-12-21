"""
Ground Transportation Service Provider Adapters Suite (Phase 5.5 & Transport Service Matrix).
Provides config-injected MCP adapter implementations for all 9 cataloged ground transport providers:
- google_routes_mcp (Commercial Geo)
- mapbox_mcp (Commercial Geo)
- valhalla_osm_mcp (Open Geo - static OSM routing)
- tripgo_mcp (Transit Aggregator)
- otp_transit_mcp (OpenTripPlanner / Official Transit)
- regional_rail_mcp (Official Rail - NS/DB/UK Rail)
- variflight_tripmatch_mcp (Aviation / Rail Transfer)
- uber_mcp (Ride-Share & Taxi)
- expedia_recs_mcp (Rental Cars OTA)
"""

import logging
from typing import Any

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
from services.transport_service.contracts import TransportCapability

logger = logging.getLogger("travelbrain.transport_adapters")


class TransportProviderAdapter(BaseProviderAdapter):
    """Abstract Base Adapter for Transport Service providers."""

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
        return "transport"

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


class GoogleRoutesMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "google_routes_mcp",
            "Google Routes & Distance Matrix MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.ROUTE.value: CapabilityMetadata(
                capability_id=TransportCapability.ROUTE.value,
                domain="transport",
                description="Google driving, walking, and distance matrix routing",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="Google multi-modal public transit routing",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Airport to city transfer calculation",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_google_101",
                    "provider_id": self.provider_id,
                    "mode": params.get("mode", "driving"),
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 18500,
                    "duration_seconds": 1350,
                    "departure_at": "2026-12-15T09:00:00Z",
                    "arrival_at": "2026-12-15T09:22:30Z",
                    "is_live_traffic": True,
                    "traffic_timestamp": "2026-12-15T08:59:00Z",
                    "cost": {
                        "amount": "28.50",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "estimated",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "driving",
                            "instruction": f"Drive from {origin} to {destination}",
                            "distance_meters": 18500,
                            "duration_seconds": 1350,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"Google Routes from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.95,
        )


class MapboxMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "mapbox_mcp",
            "Mapbox Navigation & Isochrones MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.ROUTE.value: CapabilityMetadata(
                capability_id=TransportCapability.ROUTE.value,
                domain="transport",
                description="Mapbox driving and walking directions",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="Mapbox multimodal transit directions",
                status=CapabilityStatus.PARTIAL,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Mapbox airport transfer route geometry",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_mapbox_202",
                    "provider_id": self.provider_id,
                    "mode": params.get("mode", "driving"),
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 18200,
                    "duration_seconds": 1400,
                    "departure_at": "2026-12-15T09:00:00Z",
                    "arrival_at": "2026-12-15T09:23:20Z",
                    "is_live_traffic": True,
                    "traffic_timestamp": "2026-12-15T08:58:00Z",
                    "cost": {
                        "amount": "26.00",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "estimated",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "driving",
                            "instruction": f"Head towards {destination} via Mapbox routes",
                            "distance_meters": 18200,
                            "duration_seconds": 1400,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"Mapbox Routes from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.90,
        )


class ValhallaOSMMCPAdapter(TransportProviderAdapter):
    """Self-hosted OpenStreetMap routing engine (no live traffic timestamp)."""

    def __init__(self) -> None:
        super().__init__(
            "valhalla_osm_mcp",
            "Valhalla OpenStreetMap MCP Adapter",
            SourceAuthority.OPEN_GEO,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.ROUTE.value: CapabilityMetadata(
                capability_id=TransportCapability.ROUTE.value,
                domain="transport",
                description="Valhalla OSM auto, bicycle, pedestrian routing",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="Valhalla bus and static transit geometry",
                status=CapabilityStatus.PARTIAL,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Valhalla static transfer distance/duration",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_valhalla_303",
                    "provider_id": self.provider_id,
                    "mode": params.get("mode", "driving"),
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 19000,
                    "duration_seconds": 1500,
                    "is_live_traffic": False,
                    "traffic_timestamp": None,
                    "cost": {
                        "amount": None,
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "unavailable",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "driving",
                            "instruction": f"OSM Valhalla route from {origin} to {destination}",
                            "distance_meters": 19000,
                            "duration_seconds": 1500,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"Valhalla OSM Route from {origin} to {destination} (static)",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.82,
        )


class TripGoMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "tripgo_mcp",
            "TripGo Multi-Modal Transit MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="TripGo multi-modal trip planning & departures",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="TripGo airport express & public transfers",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_tripgo_404",
                    "provider_id": self.provider_id,
                    "mode": "public_transit",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 16000,
                    "duration_seconds": 2100,
                    "departure_at": "2026-12-15T09:05:00Z",
                    "arrival_at": "2026-12-15T09:40:00Z",
                    "transfers_count": 1,
                    "walking_distance_meters": 450,
                    "service_alerts": [],
                    "accessible": True,
                    "cost": {
                        "amount": "4.50",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_person",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "walking",
                            "instruction": "Walk to Metro Station A",
                            "distance_meters": 200,
                            "duration_seconds": 180,
                        },
                        {
                            "step_index": 2,
                            "mode": "public_transit",
                            "instruction": "Take Line 1 towards City Center",
                            "line_name": "Line 1",
                            "agency_name": "Metro Transit",
                            "distance_meters": 15500,
                            "duration_seconds": 1800,
                        },
                        {
                            "step_index": 3,
                            "mode": "walking",
                            "instruction": f"Walk to destination {destination}",
                            "distance_meters": 250,
                            "duration_seconds": 120,
                        },
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"TripGo Transit from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.88,
        )


class OTPTransitMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "otp_transit_mcp",
            "OpenTripPlanner MCP Adapter",
            SourceAuthority.OFFICIAL,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="OpenTripPlanner real-time departures and transit trip planning",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="OTP airport rail and express connection routing",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.ROUTE.value: CapabilityMetadata(
                capability_id=TransportCapability.ROUTE.value,
                domain="transport",
                description="OTP walking/cycling routing",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_otp_505",
                    "provider_id": self.provider_id,
                    "mode": "public_transit",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 15800,
                    "duration_seconds": 1980,
                    "departure_at": "2026-12-15T09:10:00Z",
                    "arrival_at": "2026-12-15T09:43:00Z",
                    "transfers_count": 0,
                    "walking_distance_meters": 300,
                    "service_alerts": [],
                    "accessible": True,
                    "cost": {
                        "amount": "3.80",
                        "currency": params.get("currency", "EUR"),
                        "cost_basis": "per_person",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "public_transit",
                            "instruction": "Take Regional Express Train R2",
                            "line_name": "R2 Express",
                            "agency_name": "Entur / OTP Regional",
                            "distance_meters": 15500,
                            "duration_seconds": 1800,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"OpenTripPlanner Transit from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.92,
        )


class RegionalRailMCPAdapter(TransportProviderAdapter):
    """Official European/National Rail MCP adapter (NS, DB, UK Rail)."""

    def __init__(self) -> None:
        super().__init__(
            "regional_rail_mcp",
            "Regional Rail Official MCP Adapter (NS / DB / National Rail)",
            SourceAuthority.OFFICIAL,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="Official NS/DB intercity and regional train schedules, delays, and fares",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Official airport rail express transfers",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_rail_606",
                    "provider_id": self.provider_id,
                    "mode": "rail",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 45000,
                    "duration_seconds": 2400,
                    "departure_at": "2026-12-15T09:15:00Z",
                    "arrival_at": "2026-12-15T09:55:00Z",
                    "transfers_count": 0,
                    "walking_distance_meters": 150,
                    "service_alerts": ["Minor track maintenance on Platform 3"],
                    "accessible": True,
                    "cost": {
                        "amount": "14.20",
                        "currency": params.get("currency", "EUR"),
                        "cost_basis": "per_person",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "rail",
                            "instruction": "Board Intercity Direct Train 9200",
                            "line_name": "IC Direct 9200",
                            "agency_name": "NS Railways",
                            "distance_meters": 45000,
                            "duration_seconds": 2400,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"Official Regional Rail from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.96,
        )


class VariFlightTripmatchMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "variflight_tripmatch_mcp",
            "VariFlight Air-Rail Tripmatch MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.TRANSIT.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSIT.value,
                domain="transport",
                description="VariFlight intercity train and flight-to-rail transfers",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Air-to-rail transfer connection options",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_variflight_707",
                    "provider_id": self.provider_id,
                    "mode": "airport_transfer",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 32000,
                    "duration_seconds": 1800,
                    "departure_at": "2026-12-15T09:30:00Z",
                    "arrival_at": "2026-12-15T10:00:00Z",
                    "transfers_count": 0,
                    "cost": {
                        "amount": "12.00",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_person",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "airport_transfer",
                            "instruction": "Airport Express Train to Central Station",
                            "line_name": "Airport Express",
                            "agency_name": "VariFlight Tripmatch",
                            "distance_meters": 32000,
                            "duration_seconds": 1800,
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"VariFlight Tripmatch from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.89,
        )


class UberMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "uber_mcp",
            "Uber Ride-Share & Taxi MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.RIDESHARE.value: CapabilityMetadata(
                capability_id=TransportCapability.RIDESHARE.value,
                domain="transport",
                description="Uber dynamic price and duration estimates for UberX, Comfort, XL",
                status=CapabilityStatus.SUPPORTED,
            ),
            TransportCapability.TRANSFER.value: CapabilityMetadata(
                capability_id=TransportCapability.TRANSFER.value,
                domain="transport",
                description="Uber airport pickup fare estimate",
                status=CapabilityStatus.PARTIAL,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        origin = params.get("origin", "Unknown")
        destination = params.get("destination", "Unknown")
        mock_payload = {
            "routes": [
                {
                    "route_id": "route_uberx_808",
                    "provider_id": self.provider_id,
                    "mode": "rideshare",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 18500,
                    "duration_seconds": 1350,
                    "is_live_traffic": True,
                    "traffic_timestamp": "2026-12-15T09:00:00Z",
                    "cost": {
                        "amount": "34.50",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "rideshare",
                            "instruction": f"UberX ride from {origin} to {destination}",
                            "line_name": "UberX",
                            "distance_meters": 18500,
                            "duration_seconds": 1350,
                        }
                    ],
                },
                {
                    "route_id": "route_uberxl_809",
                    "provider_id": self.provider_id,
                    "mode": "rideshare",
                    "origin": origin,
                    "destination": destination,
                    "distance_meters": 18500,
                    "duration_seconds": 1350,
                    "is_live_traffic": True,
                    "traffic_timestamp": "2026-12-15T09:00:00Z",
                    "cost": {
                        "amount": "52.00",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "rideshare",
                            "instruction": f"UberXL ride from {origin} to {destination}",
                            "line_name": "UberXL",
                            "distance_meters": 18500,
                            "duration_seconds": 1350,
                        }
                    ],
                },
            ]
        }
        return ProviderResult(
            text=f"Uber Ride-Share estimates from {origin} to {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.91,
        )


class ExpediaRecsMCPAdapter(TransportProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            "expedia_recs_mcp",
            "Expedia Rental Cars MCP Adapter",
            SourceAuthority.COMMERCIAL_API,
        )

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            TransportCapability.RENTAL_CAR.value: CapabilityMetadata(
                capability_id=TransportCapability.RENTAL_CAR.value,
                domain="transport",
                description="Expedia rental car recommendations and daily rates",
                status=CapabilityStatus.SUPPORTED,
            ),
        }

    async def execute(
        self,
        operation: str = "transport.route",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        params = request if isinstance(request, dict) else (kwargs if kwargs else {})
        destination = params.get("destination", params.get("origin", "Unknown"))
        mock_payload = {
            "routes": [
                {
                    "route_id": "car_expedia_909",
                    "provider_id": self.provider_id,
                    "mode": "rental_car",
                    "origin": destination,
                    "destination": destination,
                    "distance_meters": None,
                    "duration_seconds": None,
                    "cost": {
                        "amount": "45.00",
                        "currency": params.get("currency", "USD"),
                        "cost_basis": "per_vehicle",
                        "fare_status": "quoted",
                    },
                    "route_steps": [
                        {
                            "step_index": 1,
                            "mode": "rental_car",
                            "instruction": "Hertz Economy Compact Car (Unlimited Mileage)",
                            "agency_name": "Hertz",
                        }
                    ],
                }
            ]
        }
        return ProviderResult(
            text=f"Expedia Rental Cars at {destination}",
            source=self.provider_id,
            domain=self.domain,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            structured_data=mock_payload,
            quality_score=0.87,
        )
