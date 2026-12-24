"""Versioned structured itinerary contract and deterministic validation."""

from __future__ import annotations

import re
from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ItemKind(StrEnum):
    ACTIVITY = "activity"
    MEAL = "meal"
    TRANSIT = "transit"
    FLIGHT = "flight"
    ACCOMMODATION = "accommodation"
    OTHER = "other"


class DiagnosticSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class ProviderStatus(StrEnum):
    LIVE = "live"
    CACHED = "cached"
    DEGRADED_FALLBACK = "degraded_fallback"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    ERROR = "error"
    ESTIMATED = "estimated"


class ClaimType(StrEnum):
    FACT = "fact"
    RECOMMENDATION = "recommendation"
    ESTIMATE = "estimate"
    INFERENCE = "inference"


class ClaimEvidenceStatus(StrEnum):
    VERIFIED_SOURCE_FACT = "VERIFIED_SOURCE_FACT"
    ESTIMATE = "ESTIMATE"
    AI_INFERENCE = "AI_INFERENCE"
    CONFLICTED = "CONFLICTED"
    UNSUPPORTED = "UNSUPPORTED"


class OutputStatus(StrEnum):
    VALIDATED = "validated"
    DEGRADED = "degraded"
    FAILED = "failed"


def _domains_match(expected: str, actual: str) -> bool:
    aliases = {
        "visa": "requirements",
        "safety": "requirements",
        "entry_requirements": "requirements",
        "activity": "activities",
        "accommodation": "hotel",
        "transit": "transport",
    }
    return aliases.get(expected.casefold(), expected.casefold()) == aliases.get(
        actual.casefold(), actual.casefold()
    )


class EvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    domain: str
    provider_id: str | None = None
    provider_status: str | None = None
    fetched_at: datetime | None = None
    expires_at: datetime | None = None
    source_url: str | None = None
    authority: str | None = None
    official_source: bool = False
    quality_score: float | None = Field(default=None, ge=0, le=1)


class FlightDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    carrier: str | None = None
    flight_number: str | None = None
    origin: str | None = None
    destination: str | None = None
    departure_at: datetime | None = None
    arrival_at: datetime | None = None


class AccommodationDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_name: str | None = None
    check_in: Date | None = None
    check_out: Date | None = None
    address: str | None = None


class TransportDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str | None = None
    origin: str | None = None
    destination: str | None = None
    departure_at: datetime | None = None
    arrival_at: datetime | None = None


class ItineraryItemContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=255)
    description: str = ""
    kind: ItemKind = ItemKind.ACTIVITY
    start_time: datetime | None = None
    end_time: datetime | None = None
    destination: str | None = None
    location: str | None = None
    estimated_cost: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    evidence_refs: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)
    flight: FlightDetails | None = None
    accommodation: AccommodationDetails | None = None
    transport: TransportDetails | None = None


class ItineraryDayContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day_number: int = Field(ge=1, le=366)
    date: Date | None = None
    destination: str | None = None
    items: list[ItineraryItemContract] = Field(default_factory=list)


class BudgetLineContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str
    amount: Decimal = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)
    evidence_refs: list[str] = Field(default_factory=list)


class ClaimContract(BaseModel):
    claim_id: str
    text: str
    domain: str
    claim_type: ClaimType = ClaimType.FACT
    evidence_refs: list[str] = Field(default_factory=list)
    status: ClaimEvidenceStatus = ClaimEvidenceStatus.AI_INFERENCE
    confidence: float | None = Field(default=None, ge=0, le=1)
    conflicts: list[str] = Field(default_factory=list)


class ItineraryDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str = "1.0"
    title: str
    destination: str | None = None
    start_date: Date | None = None
    end_date: Date | None = None
    days: list[ItineraryDayContract] = Field(default_factory=list)
    budget_lines: list[BudgetLineContract] = Field(default_factory=list)
    budget_total: Decimal | None = Field(default=None, ge=0)
    budget_currency: str | None = Field(default=None, min_length=3, max_length=3)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    claims: list[ClaimContract] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def require_supported_schema(self) -> ItineraryDocument:
        if self.schema_version != "1.0":
            raise ValueError("unsupported itinerary schema_version")
        return self


class ValidationDiagnostic(BaseModel):
    code: str
    severity: DiagnosticSeverity
    json_path: str
    message: str
    remediation: str


class ItineraryValidation(BaseModel):
    valid: bool
    diagnostics: list[ValidationDiagnostic] = Field(default_factory=list)
    repair_attempts: int = 0


class GenerationMetadata(BaseModel):
    provider: str | None = None
    model: str | None = None
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    repair_attempts: int = 0
    personalization_applied: list[str] = Field(default_factory=list)
    personalization_ignored: list[str] = Field(default_factory=list)


class ItineraryResponseEnvelope(BaseModel):
    schema_version: str = "1.0"
    status: OutputStatus = OutputStatus.VALIDATED
    structured_data: ItineraryDocument
    narrative: str
    validation: ItineraryValidation
    warnings: list[str] = Field(default_factory=list)
    generation: GenerationMetadata = Field(default_factory=GenerationMetadata)


def validate_itinerary(document: ItineraryDocument) -> ItineraryValidation:
    """Validate normalized itinerary values without I/O or model calls."""
    diagnostics: list[ValidationDiagnostic] = []

    def add(code: str, path: str, message: str, remediation: str) -> None:
        diagnostics.append(
            ValidationDiagnostic(
                code=code,
                severity=DiagnosticSeverity.ERROR,
                json_path=path,
                message=message,
                remediation=remediation,
            )
        )

    def compare_datetimes(left: datetime, right: datetime) -> int | None:
        """Return -1/0/1, or None when timezone awareness is inconsistent."""
        if (left.tzinfo is None) != (right.tzinfo is None):
            return None
        if left < right:
            return -1
        if left > right:
            return 1
        return 0

    if document.start_date and document.end_date:
        if document.end_date < document.start_date:
            add(
                "DATE_RANGE_REVERSED",
                "$.end_date",
                "End date precedes start date.",
                "Correct the trip date range.",
            )
        else:
            expected = (document.end_date - document.start_date).days + 1
            if len(document.days) != expected:
                add(
                    "DAY_COUNT_MISMATCH",
                    "$.days",
                    "Day count does not match the trip date range.",
                    "Provide exactly one itinerary day for every trip date.",
                )

    seen_days: set[int] = set()
    refs = {entry.evidence_id for entry in document.evidence}
    evidence_domains = {entry.evidence_id: entry.domain for entry in document.evidence}
    for i, day in enumerate(document.days):
        path = f"$.days[{i}]"
        if day.day_number in seen_days:
            add(
                "DUPLICATE_DAY",
                f"{path}.day_number",
                "Day number is duplicated.",
                "Keep one entry per day number.",
            )
        seen_days.add(day.day_number)
        if document.start_date:
            if day.day_number > (
                (document.end_date - document.start_date).days + 1
                if document.end_date and document.end_date >= document.start_date
                else 366
            ):
                add(
                    "DAY_NUMBER_OUT_OF_RANGE",
                    f"{path}.day_number",
                    "Day number falls outside the trip date range.",
                    "Use a day number within the requested trip dates.",
                )
            expected_date = Date.fromordinal(document.start_date.toordinal() + day.day_number - 1)
            if day.date and day.date != expected_date:
                add(
                    "DAY_DATE_MISMATCH",
                    f"{path}.date",
                    "Day date does not match its position.",
                    "Set the date from the trip start date and day number.",
                )
        previous_start: datetime | None = None
        previous_end: datetime | None = None
        titles: set[str] = set()
        for j, item in enumerate(day.items):
            ipath = f"{path}.items[{j}]"
            title = re.sub(r"\\W+", " ", item.title.casefold()).strip()
            if title in titles:
                add(
                    "DUPLICATE_ACTIVITY",
                    f"{ipath}.title",
                    "Duplicate activity on the same day.",
                    "Remove or distinguish the duplicate.",
                )
            titles.add(title)

            if item.start_time and item.end_time:
                duration_order = compare_datetimes(item.start_time, item.end_time)
                if duration_order is None:
                    add(
                        "INCONSISTENT_TIMEZONE_AWARENESS",
                        f"{ipath}.start_time",
                        "Start and end timestamps mix timezone-aware and naive values.",
                        "Use timezone-aware timestamps consistently.",
                    )
                elif duration_order >= 0:
                    add(
                        "INVALID_DURATION",
                        f"{ipath}.end_time",
                        "Item end must be after its start.",
                        "Correct or omit the time interval.",
                    )
            if item.start_time:
                if previous_start:
                    order = compare_datetimes(previous_start, item.start_time)
                    if order is None:
                        add(
                            "INCONSISTENT_TIMEZONE_AWARENESS",
                            f"{ipath}.start_time",
                            "Activity timestamps mix timezone-aware and naive values.",
                            "Use timezone-aware timestamps consistently.",
                        )
                    elif order > 0:
                        add(
                            "ACTIVITY_ORDER_INVALID",
                            f"{ipath}.start_time",
                            "Activities are not ordered by start time.",
                            "Sort activities chronologically within each day.",
                        )
                if previous_end:
                    overlap_order = compare_datetimes(previous_end, item.start_time)
                    if overlap_order is None:
                        add(
                            "INCONSISTENT_TIMEZONE_AWARENESS",
                            f"{ipath}.start_time",
                            "Adjacent activity timestamps mix timezone-aware and naive values.",
                            "Use timezone-aware timestamps consistently.",
                        )
                    elif overlap_order > 0:
                        add(
                            "TIME_OVERLAP",
                            f"{ipath}.start_time",
                            "Itinerary items overlap.",
                            "Adjust the item times to avoid overlap.",
                        )
                previous_start = item.start_time
            if item.end_time:
                previous_end = item.end_time

            for field_name, interval_start, interval_end in (
                ("flight", item.flight.departure_at, item.flight.arrival_at)
                if item.flight
                else ("", None, None),
                ("transport", item.transport.departure_at, item.transport.arrival_at)
                if item.transport
                else ("", None, None),
            ):
                if (
                    interval_start
                    and interval_end
                    and (compare_datetimes(interval_start, interval_end) in {0, 1, None})
                ):
                    add(
                        "INVALID_SEGMENT_INTERVAL",
                        f"{ipath}.{field_name}.arrival_at",
                        f"{field_name.title()} arrival must be after departure.",
                        "Correct the segment's departure and arrival timestamps.",
                    )
            if item.accommodation:
                stay = item.accommodation
                if stay.check_in and stay.check_out and stay.check_out <= stay.check_in:
                    add(
                        "INVALID_STAY_INTERVAL",
                        f"{ipath}.accommodation.check_out",
                        "Accommodation check-out must be after check-in.",
                        "Correct the accommodation stay dates.",
                    )
            if (
                item.destination
                and day.destination
                and item.destination.casefold() != day.destination.casefold()
            ):
                add(
                    "ITEM_DESTINATION_MISMATCH",
                    f"{ipath}.destination",
                    "Item destination conflicts with its itinerary day.",
                    "Align the item destination with the day destination.",
                )
            if day.date:
                for time_field, time_value in (
                    ("start_time", item.start_time),
                    ("end_time", item.end_time),
                ):
                    if time_value and time_value.date() != day.date:
                        add(
                            "ITEM_DATE_MISMATCH",
                            f"{ipath}.{time_field}",
                            "Activity timestamp falls outside its itinerary day.",
                            "Use timestamps on the itinerary day's local date.",
                        )

            for ref in item.evidence_refs:
                if ref not in refs:
                    add(
                        "UNKNOWN_EVIDENCE_REF",
                        f"{ipath}.evidence_refs",
                        "Evidence reference is not present in the document.",
                        "Remove the reference or include its evidence record.",
                    )
                elif item.kind.value in {
                    "flight",
                    "accommodation",
                    "transit",
                    "activity",
                    "meal",
                }:
                    expected_domain = {
                        "flight": "flight",
                        "accommodation": "hotel",
                        "transit": "transport",
                        "activity": "activities",
                        "meal": "activities",
                    }[item.kind.value]
                    if evidence_domains.get(ref) != "provider" and not _domains_match(
                        expected_domain, evidence_domains.get(ref, "")
                    ):
                        add(
                            "EVIDENCE_DOMAIN_MISMATCH",
                            f"{ipath}.evidence_refs",
                            "Evidence domain does not support this itinerary item type.",
                            f"Reference {expected_domain} evidence for this item.",
                        )

    if document.start_date and document.end_date and document.end_date >= document.start_date:
        expected_days = (document.end_date - document.start_date).days + 1
        expected_numbers = set(range(1, expected_days + 1))
        if seen_days and seen_days != expected_numbers:
            add(
                "DAY_SEQUENCE_INCOMPLETE",
                "$.days",
                "Day numbers must be contiguous and start at one.",
                "Provide days numbered consecutively from 1 through the trip duration.",
            )

    for i, line in enumerate(document.budget_lines):
        for ref in line.evidence_refs:
            if ref not in refs:
                add(
                    "UNKNOWN_EVIDENCE_REF",
                    f"$.budget_lines[{i}].evidence_refs",
                    "Evidence reference is not present in the document.",
                    "Remove the reference or include its evidence record.",
                )
    currencies = {line.currency.upper() for line in document.budget_lines}
    if len(currencies) > 1:
        add(
            "BUDGET_CURRENCY_MISMATCH",
            "$.budget_lines",
            "Budget lines use different currencies.",
            "Convert all budget lines to one stated currency before totaling.",
        )
    if document.budget_currency and currencies and currencies != {document.budget_currency.upper()}:
        add(
            "BUDGET_TOTAL_CURRENCY_MISMATCH",
            "$.budget_currency",
            "Budget summary currency conflicts with its line items.",
            "Use one currency consistently or convert line items before totaling.",
        )
    if document.budget_total is not None and document.budget_lines:
        calculated = sum((line.amount for line in document.budget_lines), Decimal(0))
        if calculated != document.budget_total:
            add(
                "BUDGET_TOTAL_MISMATCH",
                "$.budget_total",
                "Budget total does not equal the sum of line items.",
                "Recalculate the total using decimal line amounts.",
            )

    for i, claim in enumerate(document.claims):
        for ref in claim.evidence_refs:
            if ref not in refs:
                add(
                    "UNKNOWN_CLAIM_EVIDENCE_REF",
                    f"$.claims[{i}].evidence_refs",
                    "Claim references evidence that is not present in the document.",
                    "Remove the reference or include its evidence record.",
                )
            elif evidence_domains.get(ref) != "provider" and not _domains_match(
                claim.domain, evidence_domains.get(ref, "")
            ):
                add(
                    "CLAIM_EVIDENCE_DOMAIN_MISMATCH",
                    f"$.claims[{i}].evidence_refs",
                    "Claim evidence belongs to a different domain.",
                    "Use evidence from the claim's domain.",
                )
    return ItineraryValidation(valid=not diagnostics, diagnostics=diagnostics)


def project_to_legacy(
    document: ItineraryDocument,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    category_map = {
        ItemKind.FLIGHT: "flight",
        ItemKind.ACCOMMODATION: "hotel",
        ItemKind.TRANSIT: "transit",
        ItemKind.MEAL: "meal",
        ItemKind.ACTIVITY: "activity",
        ItemKind.OTHER: "activity",
    }
    items: list[dict[str, Any]] = []
    for day in document.days:
        for order, item in enumerate(day.items, 1):
            items.append(
                {
                    "day_number": day.day_number,
                    "sort_order": order,
                    "title": item.title,
                    "description": item.description,
                    "category": category_map[item.kind],
                    "start_time": item.start_time.isoformat() if item.start_time else None,
                    "end_time": item.end_time.isoformat() if item.end_time else None,
                    "location_name": item.location,
                    "estimated_cost": float(item.estimated_cost or Decimal(0)),
                    "currency": item.currency or "USD",
                    "metadata": {
                        "generation": {
                            "source": "structured_synthesis",
                            "evidence_refs": item.evidence_refs,
                        }
                    },
                }
            )
    budget_map = {
        "flight": "flights",
        "accommodation": "lodging",
        "activity": "activities",
        "meal": "food",
        "transit": "transit",
        "other": "misc",
    }
    budgets = [
        {
            "category": budget_map.get(line.category, "misc"),
            "allocated_amount": float(line.amount),
            "actual_amount": 0.0,
            "currency": line.currency,
            "notes": "Generated budget estimate",
        }
        for line in document.budget_lines
    ]
    return items, budgets


def render_narrative(document: ItineraryDocument) -> str:
    lines = [f"# {document.title}"]
    if document.destination:
        lines.append(f"Destination: {document.destination}")
    for day in sorted(document.days, key=lambda d: d.day_number):
        label = f"Day {day.day_number}" + (f" — {day.date.isoformat()}" if day.date else "")
        lines.append(f"\n## {label}")
        for item in day.items:
            claim = next((c for c in document.claims if c.text.startswith(item.title)), None)
            claim_status = claim.status if claim else "AI_INFERENCE"
            marker = (
                "[Inference] "
                if claim_status == "AI_INFERENCE"
                else "[Estimate] "
                if claim_status == "ESTIMATE"
                else "[Unverified] "
                if claim_status in {"UNSUPPORTED", "CONFLICTED"}
                else ""
            )
            lines.append(
                f"- {marker}{item.title}" + (f": {item.description}" if item.description else "")
            )
    if document.warnings:
        lines.append("\n## Warnings\n" + "\n".join(f"- {warning}" for warning in document.warnings))
    return "\n".join(lines)
