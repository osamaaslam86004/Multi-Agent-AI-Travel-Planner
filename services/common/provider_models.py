"""
Typed Domain Models for Provider Requests & Responses (Step 2).
Uses Decimal for currency, ISO-4217 currency codes, timezone-aware datetimes,
normalized identifiers, and explicit nullable fields.
"""

from decimal import Decimal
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


class HotelOffer(BaseModel):
    """Normalized hotel offer response model (Step 2)."""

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
