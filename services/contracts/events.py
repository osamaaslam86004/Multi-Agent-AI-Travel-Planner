"""
Versioned Event and Stream Payload Contracts for Event-Driven Architecture.
Supports CloudEvents v1.0 specification with explicit event_versioning.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class CloudEventV1(BaseModel, Generic[T]):
    specversion: str = "1.0"
    event_version: str = "1.0.0"
    id: str = Field(default_factory=lambda: f"evt_{uuid.uuid4().hex}")
    source: str
    type: str
    time: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    datacontenttype: str = "application/json"
    subject: str | None = None
    dataschema: str | None = "https://travelbrain.ai/schemas/v1"
    traceparent: str | None = None
    tenant_id: str | None = "default"
    data: T


CloudEvent = CloudEventV1
# Stream and Event Map Constants
DOMAIN_STREAM_MAP = {
    "flight": "stream:travel:flight:events",
    "hotel": "stream:travel:hotel:events",
    "weather": "stream:travel:weather:events",
    "destination": "stream:travel:destination:events",
    "activities": "stream:travel:activities:events",
    "transport": "stream:travel:transport:events",
    "requirements": "stream:travel:requirements:events",
}
EVENT_STREAM_MAP = DOMAIN_STREAM_MAP
STREAM_DOMAIN_MAP = {v: k for k, v in DOMAIN_STREAM_MAP.items()}


# Domain Payloads
class PlanningInitiatedPayload(BaseModel):
    correlation_id: str = "none"
    trip_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    destination: str | None = None
    departure_city: str | None = None
    origin: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    dates: str | None = None
    requested_domains: list[str] | None = None
    requested_capabilities: list[str] | None = None
    locale: str | None = "en-US"
    currency: str | None = "USD"
    origin_nationality: str | None = None
    transit_country: str | None = None
    cache_control_no_cache: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class FlightResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class HotelResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class WeatherResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class DestinationResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class ActivityResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class TransportResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class RequirementsResultPayload(BaseModel):
    correlation_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    user_id: str = "unknown"
    tenant_id: str = "default"
    user_query: str = ""
    success: bool
    results: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    error: str | None = None


class SynthesisCompletedPayload(BaseModel):
    correlation_id: str
    user_id: str
    trip_id: str | None = None
    attempt_id: str | None = None
    tenant_id: str = "default"
    user_query: str
    flight_results: str = ""
    hotel_results: str = ""
    weather_results: str = ""
    destination_results: str = ""
    activities_results: str = ""
    transport_results: str = ""
    requirements_results: str = ""
    itinerary: str
    final_response: str
    flight_degraded: bool = False
    hotel_degraded: bool = False
    weather_degraded: bool = False
    destination_degraded: bool = False
    activities_degraded: bool = False
    transport_degraded: bool = False
    requirements_degraded: bool = False
    llm_calls: int = 1
    provider_results_metadata: dict[str, dict[str, Any]] = Field(default_factory=dict)
    completed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class StreamProgressUpdate(BaseModel):
    correlation_id: str
    stage: str
    message: str
    percentage: int
    payload: dict[str, Any] | None = None


class LLMUsagePayload(BaseModel):
    tenant_id: str
    user_id: str
    correlation_id: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    cost_estimate: float


class UserAccountCreatedPayload(BaseModel):
    user_id: str
    email: str
    tenant_id: str = "default"
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
