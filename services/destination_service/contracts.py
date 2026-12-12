"""
Destination Service Contracts & Data Models (Phase 5.3).
Provides Pydantic v2 domain schemas for capability states, authority levels,
result status, context propagation, and payload envelopes.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from services.common.provider_models import (
    AttractionEntity,
    CulturalGuidance,
    DestinationOverview,
    LocalEvent,
    NeighborhoodInfo,
    SafetyAdvisory,
    TouristCaution,
    TransitOverview,
)


class DestinationCapability(str, Enum):
    OVERVIEW = "destination.overview"
    ATTRACTIONS = "destination.attractions"
    EVENTS = "destination.events"
    TRANSIT_OVERVIEW = "destination.transit_overview"
    SAFETY = "destination.safety"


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


class ResultStatus(str, Enum):
    LIVE = "LIVE"
    CACHED = "CACHED"
    ESTIMATED = "ESTIMATED"
    FALLBACK = "FALLBACK"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"


class DestinationContext(BaseModel):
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
    domain: str = "destination"
    capability: DestinationCapability | str
    status: ResultStatus = ResultStatus.LIVE
    payload: Any = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    error_details: str | None = None


class OfficialClaim(BaseModel):
    claim_id: str
    statement: str
    authority: SourceAuthority = SourceAuthority.OFFICIAL
    source_url: str | None = None
    published_at: str | None = None


class UGCSignal(BaseModel):
    signal_id: str
    content: str
    platform: str
    sentiment_score: float | None = None
    posted_at: str | None = None


class DestinationResearchPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    destination: str
    overview: DestinationOverview | None = None
    attractions: list[AttractionEntity] = Field(default_factory=list)
    cultural_guidance: CulturalGuidance | None = None
    transit_overview: TransitOverview | None = None
    neighborhoods: list[NeighborhoodInfo] = Field(default_factory=list)
    local_events: list[LocalEvent] = Field(default_factory=list)
    tourist_cautions: list[TouristCaution] = Field(default_factory=list)
    safety_advisories: list[SafetyAdvisory] = Field(default_factory=list)

    # Authority & signal separation
    official_claims: list[OfficialClaim] = Field(default_factory=list)
    ugc_signals: list[UGCSignal] = Field(default_factory=list)
    caution_flags: list[str] = Field(default_factory=list)

    # Dual Timestamps
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    source_published_at: str | None = None

    primary_source_authority: SourceAuthority = SourceAuthority.WEB_SEARCH
    status: ResultStatus = ResultStatus.LIVE
    is_estimate: bool = False
    confidence_score: float = 1.0
    warnings: list[str] = Field(default_factory=list)
