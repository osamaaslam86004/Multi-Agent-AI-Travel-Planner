"""
Typed Domain Models for Provider Requests & Responses (Step 2 & Phase 5 Expansion).
Uses Decimal for currency, ISO-4217 currency codes, timezone-aware datetimes,
normalized identifiers, and explicit nullable fields.
"""

from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class Money(BaseModel):
    """Normalized monetary amount with ISO currency code (Step 2)."""

    amount: Decimal
    currency: str = "USD"


class AirportInfo(BaseModel):
    """Normalized airport entity model (Step 2)."""

    iata_code: str
    name: str | None = None
    city: str | None = None
    country: str | None = None


class FlightOffer(BaseModel):
    """Normalized flight offer response model (Step 2)."""

    offer_id: str
    airline: str
    flight_number: str
    origin: str
    destination: str
    departure_time: str
    arrival_time: str
    price: Money
    available_seats: int | None = None
    raw_payload: dict[str, Any] | None = None


class FlightSearchRequest(BaseModel):
    """Normalized flight search request DTO (Step 2)."""

    origin: str | None = None
    destination: str
    departure_date: str | None = None
    return_date: str | None = None
    passengers: int = Field(default=1, ge=1)
    max_budget: Decimal | None = None
    currency: str = "USD"


class AmenityCategory(str, Enum):
    WIFI = "wifi"
    PARKING = "parking"
    POOL = "pool"
    SPA = "spa"
    GYM = "gym"
    RESTAURANT = "restaurant"
    AIR_CONDITIONING = "air_conditioning"
    FAMILY = "family"
    BUSINESS = "business"
    ACCESSIBILITY = "accessibility"
    PET_FRIENDLY = "pet_friendly"
    BREAKFAST = "breakfast"
    OTHER = "other"


class HotelOffer(BaseModel):
    """Normalized hotel offer response model (Step 2 - legacy compatible)."""

    hotel_id: str
    hotel_name: str
    location: str
    price_per_night: Money
    rating: float | None = None
    amenities: list[str] = Field(default_factory=list)
    raw_payload: dict[str, Any] | None = None


class HotelSearchRequest(BaseModel):
    """Normalized hotel search request DTO (Step 2)."""

    destination: str
    check_in_date: str | None = None
    check_out_date: str | None = None
    guests: int = Field(default=1, ge=1)
    max_price_per_night: Decimal | None = None
    currency: str = "USD"


class WeatherForecast(BaseModel):
    """Normalized weather forecast response model (Step 2)."""

    location: str
    forecast_date: str
    temperature_celsius: float | None = None
    condition: str
    humidity_percent: float | None = None
    raw_payload: dict[str, Any] | None = None


class WeatherSearchRequest(BaseModel):
    """Normalized weather lookup request DTO (Step 2)."""

    location: str
    dates: str | None = None


class ActivitySearchRequest(BaseModel):
    """Normalized activity/attraction search request DTO (Step 2)."""

    destination: str
    category: str | None = None
    max_price: Decimal | None = None
    currency: str = "USD"


# ============================================================================
# Phase 5.3 Destination Research Domain Models (Step 15 & Step 16)
# ============================================================================
class SourceAuthority(str, Enum):
    OFFICIAL = "OFFICIAL"
    OFFICIAL_GOVERNMENT = "OFFICIAL_GOVERNMENT"
    OFFICIAL_TOURISM = "OFFICIAL_TOURISM"
    OPEN_GEO = "OPEN_GEO"
    OPEN_DATA = "OPEN_DATA"
    COMMERCIAL_API = "COMMERCIAL_API"
    VERIFIED_EVENT = "VERIFIED_EVENT"
    UGC = "UGC"
    WEB_SEARCH = "WEB_SEARCH"
    COMMUNITY_SEARCH = "COMMUNITY_SEARCH"
    ESTIMATED = "ESTIMATED"


class DestinationSearchRequest(BaseModel):
    """Normalized destination research request DTO (Step 15)."""

    destination: str
    categories: list[str] | None = None
    include_events: bool = True
    include_safety: bool = True
    include_neighborhoods: bool = True
    currency: str = "USD"


class DestinationOverview(BaseModel):
    """Geographic context and general overview model (Step 15)."""

    destination_id: str
    place_name: str
    country: str | None = None
    geographic_context: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    overview_text: str
    best_time_to_visit: str | None = None


class AttractionEntity(BaseModel):
    """Normalized attraction and local experience entity (Step 15 & 16)."""

    attraction_id: str
    name: str
    category: str = "general"
    latitude: float | None = None
    longitude: float | None = None
    description: str
    opening_hours: str | None = None
    est_visit_duration_hours: float | None = None
    admission_fee: Money | None = None
    is_official: bool = False
    source_reference: str | None = None


class CulturalGuidance(BaseModel):
    """Cultural recommendations, etiquette, dress codes, and seasonal tips (Step 15)."""

    etiquette_tips: list[str] = Field(default_factory=list)
    dress_code: str | None = None
    tipping_customs: str | None = None
    seasonal_considerations: str | None = None
    language_notes: str | None = None


class TransitOverview(BaseModel):
    """Local transit, public transportation, and airport connection overview (Step 15)."""

    transit_summary: str
    available_modes: list[str] = Field(default_factory=list)
    ticketing_info: str | None = None
    airport_connection_overview: str | None = None


class NeighborhoodInfo(BaseModel):
    """Neighborhood and popular area recommendations (Step 15)."""

    neighborhood_id: str
    name: str
    vibe: str = "general"
    best_for: list[str] = Field(default_factory=list)
    description: str
    safety_rating: str | None = None


class LocalEvent(BaseModel):
    """Structured local event with date/time and source reference (Step 15)."""

    event_id: str
    title: str
    category: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    venue: str | None = None
    description: str | None = None
    source_url: str | None = None


class TouristCaution(BaseModel):
    """Evidence-based tourist cautions (phrased as cautions, not absolute labels) (Step 15)."""

    caution_id: str
    topic: str
    caution_text: str
    evidence: str
    source_reference: str | None = None


class SafetyAdvisory(BaseModel):
    """Destination-specific safety context with authority and freshness (Step 15 & 16)."""

    safety_level: str = "UNKNOWN"
    jurisdiction: str = "Government Travel Advisory"
    scope: str = "nationwide"
    advisory_text: str
    source_authority: SourceAuthority = SourceAuthority.COMMUNITY_SEARCH
    publication_date: str | None = None
    effective_date: str | None = None
    confidence_explanation: str | None = None


# ============================================================================
# Phase 5.4 Activities & Attractions Domain Models (Step 17 & Step 18)
# ============================================================================
class ReservationRequirement(str, Enum):
    RESERVATION_REQUIRED = "reservation_required"
    RESERVATION_RECOMMENDED = "reservation_recommended"
    WALK_IN_POSSIBLE = "walk_in_possible"
    UNKNOWN = "unknown"


class IndoorOutdoorClassification(str, Enum):
    INDOOR = "indoor"
    OUTDOOR = "outdoor"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class ActivityOpeningHours(BaseModel):
    """Structured local-time opening intervals with holiday/closure notes (Step 18)."""

    day_of_week: int | str
    open_time: str
    close_time: str
    holiday_exceptions: str | None = None
    closure_notes: str | None = None


class ActivityTicketPrice(BaseModel):
    """Structured ticket pricing entry with Decimal amount (Step 18)."""

    amount: Decimal
    currency: str = "USD"
    age_group: str = "general"  # adult, child, senior, general
    ticket_type: str | None = None
    valid_for_date: str | None = None


class ActivityEntity(BaseModel):
    """Normalized activity and attraction entity model (Step 17 & Step 18)."""

    activity_id: str
    provider_id: str
    external_id: str | None = None
    place_id: str | None = None
    title: str
    category: str = "general"
    description: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    local_timezone: str | None = None  # e.g. "Europe/Rome"
    duration_minutes: int | None = None
    opening_hours: list[ActivityOpeningHours] = Field(default_factory=list)
    ticket_prices: list[ActivityTicketPrice] = Field(default_factory=list)
    reservation_status: ReservationRequirement = ReservationRequirement.UNKNOWN
    booking_url: str | None = None
    family_suitable: bool | None = None
    accessible: bool | None = None
    indoor_outdoor: IndoorOutdoorClassification = IndoorOutdoorClassification.UNKNOWN
    rating: float | None = None
    review_count: int | None = None
    provenance_refs: list[str] = Field(default_factory=list)
    is_official: bool = False


# ============================================================================
# Phase 5.5 Ground Transportation Domain Models (Step 19 & Step 20)
# ============================================================================
class TransportMode(str, Enum):
    AIRPORT_TRANSFER = "airport_transfer"
    PUBLIC_TRANSIT = "public_transit"
    RAIL = "rail"
    RIDESHARE = "rideshare"
    TAXI = "taxi"
    DRIVING = "driving"
    WALKING = "walking"
    RENTAL_CAR = "rental_car"


class CostBasis(str, Enum):
    PER_PERSON = "per_person"
    PER_VEHICLE = "per_vehicle"
    PER_ROUTE = "per_route"
    PER_SEGMENT = "per_segment"


class FareStatus(str, Enum):
    QUOTED = "quoted"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class TransportCost(BaseModel):
    amount: Decimal | None = None
    currency: str = "USD"
    cost_basis: CostBasis = CostBasis.PER_PERSON
    fare_status: FareStatus = FareStatus.ESTIMATED


class RouteStep(BaseModel):
    step_index: int
    mode: TransportMode = TransportMode.PUBLIC_TRANSIT
    instruction: str
    distance_meters: int | None = None
    duration_seconds: int | None = None
    departure_at: str | None = None
    arrival_at: str | None = None
    line_name: str | None = None
    agency_name: str | None = None


class TransportRouteEntity(BaseModel):
    route_id: str
    provider_id: str
    mode: TransportMode = TransportMode.PUBLIC_TRANSIT
    origin: str
    origin_lat: float | None = None
    origin_lng: float | None = None
    destination: str
    destination_lat: float | None = None
    destination_lng: float | None = None
    distance_meters: int | None = None
    duration_seconds: int | None = None
    departure_at: str | None = None
    arrival_at: str | None = None
    departure_local: str | None = None
    arrival_local: str | None = None
    is_live_traffic: bool = False
    traffic_timestamp: str | None = None
    cost: TransportCost | None = None
    transfers_count: int | None = None
    walking_distance_meters: int | None = None
    service_alerts: list[str] = Field(default_factory=list)
    accessible: bool | None = None
    route_steps: list[RouteStep] = Field(default_factory=list)
    route_alternatives: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = 1.0
    guaranteed_travel_time: bool = False
    provenance_refs: list[str] = Field(default_factory=list)
    raw_payload: dict[str, Any] | None = None


class TransportSearchRequest(BaseModel):
    origin: str
    destination: str
    mode: TransportMode | None = None
    departure_time: str | None = None
    origin_lat: float | None = None
    origin_lng: float | None = None
    destination_lat: float | None = None
    destination_lng: float | None = None
    passengers: int = Field(default=1, ge=1)
    currency: str = "USD"
    include_alternatives: bool = False


# ============================================================================
# Phase 5.6 Travel Requirements & Destination Safety Domain Models (Steps 21 & 22)
# ============================================================================
class RequirementType(str, Enum):
    VISA = "visa"
    PASSPORT_VALIDITY = "passport_validity"
    ENTRY_RESTRICTION = "entry_restriction"
    TRANSIT_VISA = "transit_visa"
    TRAVEL_ADVISORY = "travel_advisory"
    INSURANCE = "insurance"
    EMERGENCY_CONTACT = "emergency_contact"
    HEALTH_GUIDANCE = "health_guidance"
    LOCAL_LAW = "local_law"


class RequirementRecord(BaseModel):
    """Jurisdiction-aware travel requirement and advisory record model (Steps 21 & 22)."""

    record_id: str
    origin_nationality: str | None = None
    origin_residency: str | None = None
    destination_jurisdiction: str
    transit_jurisdiction: str | None = None
    traveler_category: str = "tourist"
    travel_dates: str | None = None
    requirement_type: RequirementType = RequirementType.VISA
    summary: str
    conditions: list[str] = Field(default_factory=list)
    issuing_authority: str = "Official Border & Immigration Authority"
    official_source_url: str | None = None
    source_authority: SourceAuthority = SourceAuthority.OFFICIAL
    published_at: str | None = None
    effective_at: str | None = None
    expires_at: str | None = None
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    last_verified_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    applicability_caveats: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    disclaimer_required: bool = True
    disclaimer: str = "Official travel advisories and visa entry requirements change frequently. Verify with official embassy portals before travel."
    is_stale: bool = False
    conflict_detected: bool = False
    conflict_notes: list[str] = Field(default_factory=list)


class EmergencyContact(BaseModel):
    """Jurisdiction-specific emergency contact entry (Step 21 & 22.6)."""

    contact_id: str
    country_code: str
    jurisdiction: str
    service_type: str  # police, ambulance, fire, embassy, consulate
    phone_number: str
    notes: str | None = None
    source_url: str | None = None
    is_official: bool = True


class RequirementsSearchRequest(BaseModel):
    """Normalized search request for visa, advisories, health, and safety (Step 21)."""

    destination: str
    origin_nationality: str | None = None
    origin_residency: str | None = None
    transit_country: str | None = None
    travel_dates: str | None = None
    traveler_category: str = "tourist"
    include_visa: bool = True
    include_advisories: bool = True
    include_health: bool = True
    include_emergency: bool = True
    include_laws: bool = True
