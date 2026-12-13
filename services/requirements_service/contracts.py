"""
Travel Requirements & Destination Safety Contracts (Phase 5.6 - Step 21).
Provides Pydantic v2 domain schemas for visa/passport requirements, advisories,
health guidance, emergency contacts, local laws, freshness rules, and context bounds.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from services.common.provider_models import (
    EmergencyContact,
    RequirementRecord,
    RequirementsSearchRequest,
    RequirementType,
    SourceAuthority,
)

__all__ = [
    "EmergencyContact",
    "ProviderResultEnvelope",
    "RequirementCapability",
    "RequirementRecord",
    "RequirementType",
    "RequirementsContext",
    "RequirementsResearchPayload",
    "RequirementsSearchRequest",
    "ResultStatus",
    "SourceAuthority",
]


class RequirementCapability(str, Enum):
    ENTRY_RULES = "requirements.entry_rules"
    TRANSIT_VISA = "requirements.transit_visa"
    PASSPORT_VALIDITY = "requirements.passport_validity"
    INSURANCE = "requirements.insurance"
    SAFETY_ADVISORY = "safety.advisory"
    HEALTH = "safety.health"
    EMERGENCY_CONTACTS = "safety.emergency_contacts"
    LOCAL_LAWS = "safety.local_laws"


class ResultStatus(str, Enum):
    LIVE = "LIVE"
    CACHED = "CACHED"
    ESTIMATED = "ESTIMATED"
    FALLBACK = "FALLBACK"
    STALE = "STALE"
    NATIONALITY_NOT_SUPPLIED = "NATIONALITY_NOT_SUPPLIED"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"


class RequirementsContext(BaseModel):
    """Execution context and deadline bounds for requirements queries."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    tenant_id: str = "default"
    trip_id: str | None = None
    correlation_id: str = "none"
    attempt_id: int = 1
    event_id: str | None = None
    deadline_utc: datetime | None = None


class ProviderResultEnvelope(BaseModel):
    """Raw provider response envelope for requirements operations."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    provider_id: str
    domain: str = "requirements"
    capability: RequirementCapability | str
    status: ResultStatus = ResultStatus.LIVE
    payload: Any = None
    quality_score: float = 1.0
    payload_hash: str | None = None
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    error_details: str | None = None


class RequirementsResearchPayload(BaseModel):
    """Jurisdiction-scoped normalized requirements and safety response payload (Step 21 & 22)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    destination: str
    origin_nationality: str | None = None
    origin_nationality_supplied: bool = False
    transit_country: str | None = None
    status: ResultStatus = ResultStatus.LIVE
    entry_rules: list[RequirementRecord] = Field(default_factory=list)
    transit_visa_rules: list[RequirementRecord] = Field(default_factory=list)
    advisories: list[RequirementRecord] = Field(default_factory=list)
    health_guidance: list[RequirementRecord] = Field(default_factory=list)
    emergency_contacts: list[EmergencyContact] = Field(default_factory=list)
    local_laws: list[RequirementRecord] = Field(default_factory=list)
    conflict_warnings: list[str] = Field(default_factory=list)
    disclaimer_required: bool = True
    disclaimer: str = (
        "Official travel advisories and visa entry requirements change"
        " frequently. Verify with official embassy portals before travel."
    )
    degraded: bool = False
    cached: bool = False
    provider_id: str = "orizn_visa_mcp"
    domain: str = "requirements"
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    latency_ms: float | None = None
