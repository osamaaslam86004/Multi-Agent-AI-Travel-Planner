"""
Standardized Capability Catalog, Health Probe, Credential, and Context Contracts (Step 1 & Step 2).
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class CapabilityStatus(str, Enum):
    """Capability status classification for capability matrix (Step 1)."""

    SUPPORTED = "supported"
    PARTIAL = "partial"
    NOT_SUPPORTED = "not_supported"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"


class HealthState(str, Enum):
    """Health probe state classification (Step 2)."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNHEALTHY = "UNHEALTHY"
    DISABLED = "DISABLED"
    UNKNOWN = "UNKNOWN"


class CredentialStatus(str, Enum):
    """Credential validation status classification (Step 2)."""

    VALID = "valid"
    INVALID = "invalid"
    EXPIRED = "expired"
    NOT_CONFIGURED = "not_configured"
    UNKNOWN = "unknown"


class ProviderTier(str, Enum):
    """Provider selection priority tier classification (Step 3)."""

    PRIMARY = "PRIMARY"
    SECONDARY = "SECONDARY"
    FALLBACK = "FALLBACK"
    TERTIARY = "TERTIARY"


class CapabilityMetadata(BaseModel):
    """Metadata describing a single domain capability in the provider catalog (Step 1)."""

    capability_id: str = Field(
        description="Unique capability string e.g. 'flight.search'"
    )
    domain: str = Field(
        description="Governing domain e.g. 'flight', 'hotel', 'weather'"
    )
    description: str = Field(description="Human-readable operation summary")
    status: CapabilityStatus = Field(default=CapabilityStatus.SUPPORTED)
    required_inputs: list[str] = Field(default_factory=list)
    output_fields: list[str] = Field(default_factory=list)
    supported_regions: list[str] = Field(default_factory=lambda: ["global"])
    cost_model: str = Field(
        default="freemium",
        description="Cost model: 'free', 'per_request', 'subscription'",
    )
    freshness_guarantee_seconds: int | None = Field(default=None)
    notes: str | None = Field(default=None)


class CredentialValidationResult(BaseModel):
    """Structured result for credential validation without secret leakage (Step 2)."""

    status: CredentialStatus
    provider_id: str
    is_valid: bool
    message: str
    checked_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class HealthProbeResult(BaseModel):
    """Health check result for provider monitoring (Step 2)."""

    provider_id: str
    domain: str
    status: HealthState
    latency_ms: float = 0.0
    diagnostic_code: str = "OK"
    capabilities: list[str] = Field(default_factory=list)
    checked_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class ProviderContext(BaseModel):
    """Execution context for provider requests (Step 2).
    Carries trusted tenant/trip/workflow identifiers, trace context, deadline, locale/currency, and policy snapshot.
    Must not contain raw authentication secrets.
    """

    tenant_id: str = "default"
    trip_id: str | None = None
    correlation_id: str | None = None
    attempt_id: int | str | None = None
    event_id: str | None = None
    deadline_utc: Any = None
    user_id: str = "unknown"
    traceparent: str | None = None
    deadline_seconds: float = 15.0
    locale: str = "en_US"
    currency: str = "USD"
    policy_snapshot: dict[str, Any] = Field(default_factory=dict)


# Compatibility aliases and ProviderMetadata contract
ProviderCapability = CapabilityMetadata
ProviderHealthState = HealthState


class ProviderMetadata(BaseModel):
    provider_id: str
    display_name: str
    domain: str
    tier: ProviderTier = ProviderTier.PRIMARY
    capabilities: list[CapabilityMetadata] = Field(default_factory=list)
    health_state: HealthState = HealthState.HEALTHY
