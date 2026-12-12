"""
Transport Service Contracts & Data Models (Phase 5.5).
Provides Pydantic v2 domain schemas for ground transportation capabilities, result statuses,
context propagation, scheduling constraints, and payload envelopes.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from services.common.provider_models import (
    TransportRouteEntity,
)


class TransportCapability(str, Enum):
    ROUTE = "transport.route"
    TRANSIT = "transport.transit"
    TRANSFER = "transport.transfer"
    RIDESHARE = "transport.rideshare"
    RENTAL_CAR = "transport.rental_car"


class ResultStatus(str, Enum):
    LIVE = "LIVE"
    CACHED = "CACHED"
    ESTIMATED = "ESTIMATED"
    FALLBACK = "FALLBACK"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"


class TransportContext(BaseModel):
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
    domain: str = "transport"
    capability: TransportCapability | str
    status: ResultStatus = ResultStatus.LIVE
    payload: Any = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    error_details: str | None = None


class TransportSchedulingConstraint(BaseModel):
    """Structured constraints exported for synthesis_service itinerary scheduling (Step 20)."""

    route_id: str
    mode: str
    duration_seconds: int | None = None
    distance_meters: int | None = None
    guaranteed_travel_time: bool = False


class TransportSearchPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    origin: str
    destination: str
    routes: list[TransportRouteEntity] = Field(default_factory=list)
    scheduling_constraints: list[TransportSchedulingConstraint] = Field(
        default_factory=list
    )
    flags: list[str] = Field(default_factory=list)
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    status: ResultStatus = ResultStatus.LIVE
    degraded: bool = False
    confidence_score: float = 1.0
    warnings: list[str] = Field(default_factory=list)
