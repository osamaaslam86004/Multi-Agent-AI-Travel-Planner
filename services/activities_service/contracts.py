"""
Activities Service Contracts & Data Models (Phase 5.4).
Provides Pydantic v2 domain schemas for activity capabilities, result statuses,
context propagation, scheduling constraints, and payload envelopes.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from services.common.provider_models import (
    ActivityEntity,
    IndoorOutdoorClassification,
    ReservationRequirement,
)


class ActivityCapability(str, Enum):
    SEARCH = "activities.search"
    DETAILS = "activities.details"
    RAIN_ALTERNATIVES = "activities.rain_alternatives"
    AVAILABILITY = "activities.availability_check"


class ResultStatus(str, Enum):
    LIVE = "LIVE"
    CACHED = "CACHED"
    ESTIMATED = "ESTIMATED"
    FALLBACK = "FALLBACK"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"


class ActivityContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    tenant_id: str = "default"
    trip_id: str | None = None
    correlation_id: str = "none"
    attempt_id: int = 1
    event_id: str | None = None
    deadline_utc: datetime | None = None


class ProviderResultEnvelope(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    provider_id: str
    domain: str = "activities"
    capability: ActivityCapability | str
    status: ResultStatus = ResultStatus.LIVE
    payload: Any = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    error_details: str | None = None


class ActivitySchedulingConstraint(BaseModel):
    """Structured constraints exported for synthesis_service itinerary scheduling (Step 18)."""

    activity_id: str
    duration_minutes: int | None = None
    opening_intervals: list[dict[str, Any]] = Field(default_factory=list)
    reservation_status: ReservationRequirement = ReservationRequirement.UNKNOWN
    indoor_outdoor: IndoorOutdoorClassification = IndoorOutdoorClassification.UNKNOWN


class ActivitySearchPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    destination: str
    activities: list[ActivityEntity] = Field(default_factory=list)
    rain_alternatives: list[ActivityEntity] = Field(default_factory=list)
    scheduling_constraints: list[ActivitySchedulingConstraint] = Field(
        default_factory=list
    )
    flags: list[str] = Field(
        default_factory=list
    )  # RAIN_ALTERNATIVE_UNVERIFIED, ACTIVITY_AVAILABILITY_UNVERIFIED, etc.
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    status: ResultStatus = ResultStatus.LIVE
    degraded: bool = False
    confidence_score: float = 1.0
    warnings: list[str] = Field(default_factory=list)
