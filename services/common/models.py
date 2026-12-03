"""
Pydantic Domain Models for Phase 3 & Phase 4 Relational & Domain Expansion.
Covers Trip Lifecycle States, Workflow Attempts, User Preferences, Trip Versions,
Trip Collaborators, Structured Itinerary Items, Budget Entries, Saved Items,
Travel Documents, Notifications, User Feedback, and Provider Data Provenance.
"""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TripStatus = Literal[
    "DRAFT",
    "PLANNING",
    "PARTIAL",
    "COMPLETED",
    "EDITING",
    "FAILED",
    "CANCELLED",
    "ARCHIVED",
]

WorkflowAttemptStatus = Literal[
    "QUEUED",
    "RUNNING",
    "COMPLETED",
    "PARTIAL",
    "FAILED",
    "CANCELLING",
    "CANCELLED",
    "STALE",
]


class TripWorkflowAttempt(BaseModel):
    """Durable Workflow Attempt Ledger Entry."""

    model_config = ConfigDict(from_attributes=True)
    attempt_id: str = Field(..., description="Unique attempt identifier")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    trip_id: str = Field(..., description="Foreign key referencing trips")
    correlation_id: str = Field(..., description="Execution correlation identifier")
    idempotency_key: str = Field(..., description="Client or workflow idempotency key")
    workflow_mode: Literal["full", "day", "section"] = Field(default="full")
    status: WorkflowAttemptStatus = Field(default="QUEUED")
    requested_domains: list[str] = Field(default_factory=list)
    domain_states: dict[str, Any] = Field(default_factory=dict)
    attempt_number: int = Field(default=1, ge=1)
    started_at: datetime | str | None = None
    deadline_at: datetime | str | None = None
    completed_at: datetime | str | None = None
    cancelled_at: datetime | str | None = None
    last_heartbeat_at: datetime | str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_by: str = Field(..., description="User ID of creator")
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None


class UserPreferences(BaseModel):
    """User Travel Preferences & Customization Profile."""

    model_config = ConfigDict(from_attributes=True)
    preference_id: str = Field(..., description="Unique preference identifier")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    preferred_currency: str = Field(default="USD", max_length=10)
    preferred_pace: Literal["relaxed", "moderate", "fast"] = Field(default="moderate")
    budget_tier: Literal["budget", "mid_range", "luxury"] = Field(default="mid_range")
    dietary_restrictions: list[str] = Field(default_factory=list)
    preferred_airlines: list[str] = Field(default_factory=list)
    preferred_hotel_chains: list[str] = Field(default_factory=list)
    accessibility_needs: list[str] = Field(default_factory=list)
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None


class TripVersion(BaseModel):
    """Immutable Itinerary Snapshot & Version Record."""

    model_config = ConfigDict(from_attributes=True)
    version_id: str = Field(..., description="Unique version identifier")
    trip_id: str = Field(..., description="Foreign key referencing trips")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    version_number: int = Field(..., ge=1, description="Sequential version counter")
    snapshot_payload: dict[str, Any] = Field(..., description="Full trip snapshot JSON")
    change_summary: str | None = Field(None, description="Summary of changes")
    created_by: str = Field(..., description="User who generated this version")
    created_at: datetime | str | None = None


class TripCollaborator(BaseModel):
    """Trip Collaboration & Shared Permission Entry."""

    model_config = ConfigDict(from_attributes=True)
    trip_id: str = Field(..., description="Foreign key referencing trips")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    role: Literal["viewer", "editor", "co_owner"] = Field(default="viewer")
    invited_by: str = Field(..., description="User ID of inviter")
    created_at: datetime | str | None = None


class ItineraryItem(BaseModel):
    """Structured Itinerary Activity / Segment Entry."""

    model_config = ConfigDict(from_attributes=True)
    item_id: str = Field(..., description="Unique itinerary item identifier")
    trip_id: str = Field(..., description="Foreign key referencing trips")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    day_number: int = Field(..., ge=1, description="Day index of the itinerary")
    sort_order: int = Field(default=1, ge=1, description="Sort order within the day")
    title: str = Field(..., max_length=255, description="Short title of item")
    description: str | None = None
    category: Literal["flight", "hotel", "activity", "transit", "meal"] = Field(
        default="activity"
    )
    start_time: datetime | str | None = None
    end_time: datetime | str | None = None
    location_name: str | None = Field(None, max_length=255)
    latitude: float | None = None
    longitude: float | None = None
    estimated_cost: float = Field(default=0.0, ge=0.0)
    currency: str = Field(default="USD", max_length=10)
    booking_reference: str | None = Field(None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None


class BudgetEntry(BaseModel):
    """Trip Financial Budget Allocation & Tracking Record."""

    model_config = ConfigDict(from_attributes=True)
    entry_id: str = Field(..., description="Unique budget entry identifier")
    trip_id: str = Field(..., description="Foreign key referencing trips")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    category: Literal["flights", "lodging", "activities", "food", "transit", "misc"] = (
        Field(...)
    )
    allocated_amount: float = Field(default=0.0, ge=0.0)
    actual_amount: float = Field(default=0.0, ge=0.0)
    currency: str = Field(default="USD", max_length=10)
    notes: str | None = None
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None


class SavedItem(BaseModel):
    """Saved Destination, Accommodation, or Flight Bookmark."""

    model_config = ConfigDict(from_attributes=True)
    saved_id: str = Field(..., description="Unique saved item identifier")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    item_type: Literal["destination", "hotel", "flight_option"] = Field(...)
    title: str = Field(..., max_length=255)
    payload: dict[str, Any] = Field(...)
    tags: list[str] = Field(default_factory=list)
    created_at: datetime | str | None = None


class TravelDocument(BaseModel):
    """Passport, Visa, Travel Insurance, or Booking Document Record."""

    model_config = ConfigDict(from_attributes=True)
    doc_id: str = Field(..., description="Unique document identifier")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    trip_id: str | None = Field(None, description="Optional link to specific trip")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    doc_type: Literal["passport", "visa", "insurance", "ticket"] = Field(...)
    title: str = Field(..., max_length=255)
    file_path: str | None = None
    expiration_date: date | str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | str | None = None


class Notification(BaseModel):
    """User Notification & Alert Entry."""

    model_config = ConfigDict(from_attributes=True)
    notification_id: str = Field(..., description="Unique notification identifier")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    type: str = Field(..., max_length=64, description="Notification type code")
    title: str = Field(..., max_length=255)
    body: str = Field(...)
    is_read: bool = Field(default=False)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | str | None = None


class UserFeedback(BaseModel):
    """Trip Planning & AI Generation Feedback Entry."""

    model_config = ConfigDict(from_attributes=True)
    feedback_id: str = Field(..., description="Unique feedback identifier")
    user_id: str = Field(..., description="Foreign key referencing user_profiles")
    trip_id: str | None = Field(None, description="Optional link to trip")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    rating: int = Field(..., ge=1, le=5, description="Star rating 1 to 5")
    comments: str | None = None
    generation_quality_score: float | None = Field(None, ge=0.0, le=1.0)
    created_at: datetime | str | None = None


class ProviderProvenance(BaseModel):
    """External Data Provider Audit & Provenance Record."""

    model_config = ConfigDict(from_attributes=True)
    provenance_id: str = Field(..., description="Unique provenance record identifier")
    trip_id: str = Field(..., description="Foreign key referencing trips")
    tenant_id: str = Field(default="default", description="Tenant isolation key")
    provider_name: str = Field(
        ..., max_length=64, description="Provider name e.g. aviationstack"
    )
    domain: Literal["flight", "hotel", "weather"] = Field(...)
    fetch_status: Literal["live", "cached", "fallback", "error"] = Field(default="live")
    latency_ms: float | None = Field(None, ge=0.0)
    raw_payload_hash: str | None = Field(None, max_length=64)
    fetched_at: datetime | str | None = None
