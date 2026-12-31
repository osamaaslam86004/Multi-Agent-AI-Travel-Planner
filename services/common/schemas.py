"""
Shared CloudEvents schemas and Pydantic models for inter-service communication.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field, model_validator

T = TypeVar("T")


class CloudEvent(BaseModel, Generic[T]):
    """CloudEvents v1.0 specification compliant envelope."""

    specversion: str = "1.0"
    id: str = Field(default_factory=lambda: f"evt_{uuid.uuid4().hex}")
    source: str
    type: str
    time: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    datacontenttype: str = "application/json"
    subject: str | None = None
    dataschema: str | None = "https://travelbrain.ai/schemas/v1"
    tenant_id: str = "default"
    correlation_id: str | None = None
    traceparent: str | None = None
    data: T


class ProviderResult(BaseModel):
    """Explicit result returned by domain providers indicating source, degradation, and provenance metadata."""

    text: str
    source: str = "unknown"
    degraded: bool = False
    cached: bool = False
    schema_version: str = "1.0"
    status: (
        Literal["LIVE", "CACHED", "ESTIMATED", "FALLBACK", "STALE", "UNAVAILABLE", "ERROR"] | None
    ) = None
    adapter_version: str | None = None
    freshness_seconds: int | None = None
    retry_count: int = 0
    estimated_cost: float | None = None
    currency: str | None = None
    source_url: str | None = None
    warnings: list[str] = Field(default_factory=list)
    provider_attempts: list[dict[str, Any]] = Field(default_factory=list)
    domain: str | None = None
    provider_id: str | None = None
    provider_name: str | None = None
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float = 0.0
    quality_score: float = 1.0
    error: str | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None

    @model_validator(mode="after")
    def derive_status(self) -> "ProviderResult":
        if self.status is not None:
            return self
        if self.error:
            self.status = "UNAVAILABLE" if "unavailable" in self.error.lower() else "ERROR"
        elif self.is_stale:
            self.status = "STALE"
        elif self.cached:
            self.status = "CACHED"
        elif self.is_estimate:
            self.status = "ESTIMATED"
        elif self.degraded:
            self.status = "FALLBACK"
        else:
            self.status = "LIVE"
        return self


class PlanningInitiatedPayload(BaseModel):
    correlation_id: str
    user_id: str
    tenant_id: str = "default"
    user_query: str
    trip_id: str | None = None
    attempt_id: str | None = None
    planning_attempt_count: int = 1
    destination: str | None = None
    departure_city: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    dates: str | None = None
    workflow_mode: Literal["full", "day", "section"] = "full"
    target_day: int | None = None
    target_section: str | None = None
    requested_domains: list[str] | None = None
    requested_capabilities: list[str] | None = None
    locale: str | None = "en-US"
    currency: str | None = "USD"
    domain_preferences: dict[str, Any] | None = None
    origin_nationality: str | None = None
    transit_country: str | None = None
    preserve_user_edits: bool = True
    cache_control_no_cache: bool = False
    expected_version_number: int | None = None
    idempotency_key: str | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "flight"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "hotel"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "weather"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
    error: str | None = None


class SynthesisCompletedPayload(BaseModel):
    correlation_id: str
    user_id: str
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
    conflict_warnings: list[str] = Field(default_factory=list)
    workflow_mode: str = "full"
    trip_id: str | None = None
    attempt_id: str | None = None
    mode: str = "full"
    expected_version_number: int | None = None
    itinerary_items: list[dict[str, Any]] = Field(default_factory=list)
    budget_entries: list[dict[str, Any]] = Field(default_factory=list)
    schema_version: str = "1.0"
    structured_itinerary: dict[str, Any] | None = None
    itinerary_validation: dict[str, Any] | None = None
    target_day: int | None = None
    target_section: str | None = None
    preserve_user_edits: bool = True
    llm_calls: int = 1
    provider_results_metadata: dict[str, dict[str, Any]] = Field(default_factory=dict)
    completed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class StreamProgressUpdate(BaseModel):
    correlation_id: str
    stage: str
    message: str
    percentage: int
    payload: dict[str, Any] | None = None


class LLMResult(BaseModel):
    content: str
    provider_name: str
    model_name: str
    token_usage: dict[str, int] = Field(
        default_factory=lambda: {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
    )
    latency_ms: float = 0.0
    structured_data: dict[str, Any] | None = None
    response_cached: bool = False
    prompt_cache_hit_tokens: int = 0
    cache_status: str = "bypass"
    cache_scope: str | None = None
    cache_ttl_seconds: int | None = None
    cache_age_seconds: int | None = None


class PlanningCancelledPayload(BaseModel):
    trip_id: str | None = None
    correlation_id: str
    user_id: str
    tenant_id: str = "default"
    reason: str | None = None
    cancelled_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class AgentInputSnapshot(BaseModel):
    """Read-only agent input snapshot DTO decoupling trip lifecycle internals from provider adapters (P5-H05)."""

    trip_id: str
    correlation_id: str
    tenant_id: str = "default"
    user_id: str = "unknown"
    user_query: str
    destination: str | None = None
    departure_city: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    dates: str | None = None
    budget_limit: float | None = None
    traveler_count: int = 1
    workflow_mode: str = "full"


class IntelligenceEvidence(BaseModel):
    """Evidence, provenance, and time semantics for travel intelligence data (P5-H08)."""

    evidence_type: str = "official_advisory"
    source_authority: str = "government_agency"
    jurisdiction: str | None = None
    effective_date: str | None = None
    expiry_date: str | None = None
    retrieval_timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    confidence_score: float = 1.0
    disclaimer: str = (
        "Informational travel intelligence only; not official legal, visa, or health advice."
    )


class SafetyRequirementsProvenance(BaseModel):
    """Provenance and time semantics for safety, visa, and requirements data (P5-H08)."""

    source_name: str
    source_url: str | None = None
    jurisdiction: str | None = None
    verified_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    valid_until: str | None = None
    is_official_source: bool = True
    disclaimer: str = "Official travel advisories and visa entry requirements change frequently. Verify with official embassy portals before travel."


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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "destination"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "activities"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "transport"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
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
    provider_id: str | None = None
    provider_metadata: dict[str, Any] | None = None
    structured_data: dict[str, Any] | None = None
    raw_payload: dict[str, Any] | None = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    domain: str = "requirements"
    fetched_at: str | None = None
    expires_at: str | None = None
    is_stale: bool = False
    is_estimate: bool = False
    latency_ms: float | None = None
    error: str | None = None
