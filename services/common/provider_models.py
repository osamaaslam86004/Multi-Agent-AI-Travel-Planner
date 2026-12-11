"""
Typed Request/Response Domain Models for Provider Operations (Step 2).
Uses Decimal for money, ISO-4217 currency codes, timezone-aware datetimes, and explicit nullable fields.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from services.common.schemas import ProviderResult


class FlightSearchRequest(BaseModel):
    """Typed request for flight search operation."""

    departure_city: str | None = Field(
        default=None, description="IATA code or city name"
    )
    destination: str = Field(description="Destination city or airport IATA")
    departure_date: str | None = Field(
        default=None, description="Departure date ISO string YYYY-MM-DD"
    )
    return_date: str | None = Field(
        default=None, description="Return date ISO string YYYY-MM-DD"
    )
    passengers: int = Field(default=1, ge=1)
    cabin_class: str | None = Field(
        default=None, description="economy, business, first"
    )
    max_budget: Decimal | None = Field(
        default=None, description="Maximum budget threshold"
    )
    currency: str = Field(default="USD", description="ISO-4217 currency code")


class HotelSearchRequest(BaseModel):
    """Typed request for hotel search operation."""

    destination: str = Field(description="Destination city or region")
    check_in_date: str | None = Field(default=None)
    check_out_date: str | None = Field(default=None)
    guests: int = Field(default=1, ge=1)
    rooms: int = Field(default=1, ge=1)
    max_price_per_night: Decimal | None = Field(default=None)
    currency: str = Field(default="USD", description="ISO-4217 currency code")


class WeatherForecastRequest(BaseModel):
    """Typed request for weather forecast operation."""

    destination: str = Field(description="Target city or location")
    dates: str | None = Field(default=None)
    days: int = Field(default=5, ge=1, le=14)


class DestinationResearchRequest(BaseModel):
    """Typed request for destination research operation."""

    destination: str = Field(description="Destination city or region")
    topics: list[str] = Field(
        default_factory=list, description="Overview, attractions, culture, logistics"
    )


class ActivitySearchRequest(BaseModel):
    """Typed request for activities & attractions search operation."""

    destination: str = Field(description="Target city or location")
    category: str | None = Field(default=None)
    dates: str | None = Field(default=None)


class TransportRouteRequest(BaseModel):
    """Typed request for transit and route operation."""

    origin: str = Field(description="Origin city or location")
    destination: str = Field(description="Destination city or location")
    mode: str | None = Field(
        default="transit", description="transit, driving, rail, flight"
    )


class TravelRequirementsRequest(BaseModel):
    """Typed request for visa & travel requirements operation."""

    citizenship: str = Field(
        description="ISO 2-letter country code of traveler citizenship"
    )
    destination_country: str = Field(
        description="ISO 2-letter country code of destination"
    )


class FlightOffer(BaseModel):
    """Normalized flight offer model."""

    offer_id: str
    airline: str
    flight_number: str | None = None
    origin: str
    destination: str
    departure_time: datetime | None = None
    arrival_time: datetime | None = None
    price: Decimal | None = None
    currency: str = "USD"
    seats_available: int | None = None


class HotelOffer(BaseModel):
    """Normalized hotel offer model."""

    hotel_id: str
    name: str
    location: str
    rating: float | None = None
    price_per_night: Decimal | None = None
    currency: str = "USD"
    amenities: list[str] = Field(default_factory=list)


class WeatherForecastDay(BaseModel):
    """Normalized daily weather forecast model."""

    date: str
    temp_c: float | None = None
    temp_f: float | None = None
    condition: str
    humidity: float | None = None


class NormalizedProviderResponse(BaseModel):
    """Normalized provider execution envelope combining typed data with ProviderResult."""

    success: bool
    provider_id: str
    domain: str
    operation: str
    data: Any | None = None
    provider_result: ProviderResult
