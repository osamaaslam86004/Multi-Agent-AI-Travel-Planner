"""
Version 2 REST API Transport Schemas for Phase 4 Lifecycle & Itinerary Management.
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


class TripCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    user_query: str = Field(default="", max_length=2000)
    destination: str | None = Field(default=None, max_length=200)
    departure_city: str | None = Field(default=None, max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    currency: str = Field(default="USD", max_length=10)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TripPatchRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    destination: str | None = Field(default=None, max_length=200)
    departure_city: str | None = Field(default=None, max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    currency: str | None = Field(default=None, max_length=10)
    metadata: dict[str, Any] | None = None
    expected_lock_version: int | None = Field(default=None, ge=1)


class TripPlanRequestV2(BaseModel):
    mode: Literal["full", "day", "section"] = "full"
    user_query: str | None = Field(default=None, max_length=2000)
    query: str | None = Field(default=None, max_length=2000)
    destination: str | None = Field(default=None, max_length=200)
    departure_city: str | None = Field(default=None, max_length=200)
    start_date: str | date | None = None
    end_date: str | date | None = None
    target_day: int | None = Field(default=None, ge=1)
    target_section: (
        Literal[
            "flight", "hotel", "weather", "activities", "meals", "transit", "budget"
        ]
        | None
    ) = None
    preserve_user_edits: bool = True
    idempotency_key: str | None = Field(default=None, max_length=128)


RetryDomain = Literal["flight", "hotel", "weather", "synthesis"]


def _default_retry_domains() -> list[RetryDomain]:
    return ["flight", "hotel", "weather", "synthesis"]


class TripRetryRequest(BaseModel):
    domains: list[RetryDomain] = Field(
        default_factory=_default_retry_domains,
        min_length=1,
    )
    idempotency_key: str | None = Field(default=None, max_length=128)


class TripCancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ItineraryItemCreateRequest(BaseModel):
    expected_lock_version: int | None = Field(default=None, ge=1)
    day_number: int = Field(..., ge=1)
    title: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    category: Literal["flight", "hotel", "activity", "transit", "meal"] = "activity"
    start_time: str | datetime | None = None
    end_time: str | datetime | None = None
    location_name: str | None = Field(default=None, max_length=255)
    latitude: float | None = None
    longitude: float | None = None
    estimated_cost: float = Field(default=0.0, ge=0.0)
    currency: str = Field(default="USD", max_length=10)
    booking_reference: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ItineraryItemPatchRequest(BaseModel):
    expected_lock_version: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    category: Literal["flight", "hotel", "activity", "transit", "meal"] | None = None
    start_time: str | datetime | None = None
    end_time: str | datetime | None = None
    location_name: str | None = Field(default=None, max_length=255)
    latitude: float | None = None
    longitude: float | None = None
    estimated_cost: float | None = Field(default=None, ge=0.0)
    currency: str | None = Field(default=None, max_length=10)
    booking_reference: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] | None = None


class ItineraryReorderRequest(BaseModel):
    expected_lock_version: int | None = Field(default=None, ge=1)
    day_number: int = Field(..., ge=1)
    ordered_item_ids: list[str] = Field(..., min_length=1)


class ItineraryMoveRequest(BaseModel):
    expected_lock_version: int | None = Field(default=None, ge=1)
    target_day_number: int = Field(..., ge=1)
    target_sort_order: int | None = Field(default=None, ge=1)


class BudgetEntryCreateRequest(BaseModel):
    category: Literal["flights", "lodging", "activities", "food", "transit", "misc"]
    allocated_amount: float = Field(default=0.0, ge=0.0)
    actual_amount: float = Field(default=0.0, ge=0.0)
    currency: str = Field(default="USD", max_length=10)
    notes: str | None = None


class BudgetEntryPatchRequest(BaseModel):
    allocated_amount: float | None = Field(default=None, ge=0.0)
    actual_amount: float | None = Field(default=None, ge=0.0)
    currency: str | None = Field(default=None, max_length=10)
    notes: str | None = None


class TripRestoreVersionRequest(BaseModel):
    change_summary: str | None = Field(default="Restored from snapshot")
    expected_lock_version: int | None = Field(default=None, ge=1)


class PlanningStatusResponse(BaseModel):
    trip_id: str
    status: str
    correlation_id: str
    attempt_number: int = 1
    started_at: str | None = None
    deadline_at: str | None = None
    last_heartbeat_at: str | None = None
    domains: dict[str, Any] = Field(default_factory=dict)
    cancellation_requested: bool = False
    last_error_code: str | None = None
    current_version_number: int = 1
    events_url: str | None = None


class VersionDiffResponse(BaseModel):
    trip_id: str
    version_number: int
    against_version: str = "current"
    added_items: list[dict[str, Any]] = Field(default_factory=list)
    removed_items: list[dict[str, Any]] = Field(default_factory=list)
    modified_items: list[dict[str, Any]] = Field(default_factory=list)
    metadata_changes: dict[str, Any] = Field(default_factory=dict)


class TripResponseV2(BaseModel):
    id: str
    trip_id: str | None = None
    correlation_id: str
    status: str
    query: str
    title: str | None = None
    destination: str | None = None
    departure_city: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    summary: str | None = None
    itinerary_details: dict[str, Any] | None = None
    itinerary_items: list[dict[str, Any]] = Field(default_factory=list)
    budget_entries: list[dict[str, Any]] = Field(default_factory=list)
    collaborators: list[dict[str, Any]] = Field(default_factory=list)
    providers_degraded: dict[str, bool] = Field(default_factory=dict)
    lock_version: int = 1
    created_at: str
    updated_at: str | None = None


class TripSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    trip_id: str
    tenant_id: str
    user_id: str
    correlation_id: str
    status: TripStatus
    title: str | None = None
    destination: str | None = None
    departure_city: str | None = None
    start_date: date | str | None = None
    end_date: date | str | None = None
    currency: str = "USD"
    planning_attempt_count: int = 0
    lock_version: int = 1
    created_at: datetime | str
    updated_at: datetime | str | None = None


class TripDetail(TripSummary):
    user_query: str = ""
    flight_results: str | None = None
    hotel_results: str | None = None
    weather_results: str | None = None
    itinerary: str | None = None  # legacy compatibility projection
    final_response: str | None = None  # legacy compatibility projection
    itinerary_items: list[dict[str, Any]] = Field(default_factory=list)
    budget_entries: list[dict[str, Any]] = Field(default_factory=list)
    collaborators: list[dict[str, Any]] = Field(default_factory=list)
    provider_provenance: list[dict[str, Any]] = Field(default_factory=list)
    providers_degraded: dict[str, bool] = Field(default_factory=dict)
    current_version_number: int = 0
    last_error_code: str | None = None
    last_error_message: str | None = None


class TripListResponse(BaseModel):
    items: list[TripSummary] = Field(default_factory=list)
    trips: list[dict[str, Any]] | None = None  # legacy compatibility key
    next_cursor: str | None = None
    total: int | None = None
