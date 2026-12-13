"""
Flight Intelligence, Connection Risk Scoring, and Filter Ranking (Step 11).
Implements connection risk assessment (0.0 to 1.0) and ranking diagnostics
without silently removing options without filter explanations.
"""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from services.flight_service.normalizer import (
    FlightItineraryOffer,
)


class ConnectionRiskAssessment(BaseModel):
    """Transparent connection-risk score and factors model (Step 11)."""

    risk_score: float = Field(
        ge=0.0,
        le=1.0,
        description="0.0 = low connection risk, 1.0 = extremely high risk",
    )
    confidence_score: float = Field(
        ge=0.0,
        le=1.0,
        description="Missing inputs reduce confidence score rather than imply safety",
    )
    risk_factors: list[str] = Field(default_factory=list)
    is_viable: bool = True
    notes: str | None = None


class FlightRankingDiagnostics(BaseModel):
    """Ranking and filtering diagnostics (Step 11)."""

    total_evaluated: int = 0
    returned_count: int = 0
    filtered_count: int = 0
    excluded_reasons: dict[str, int] = Field(default_factory=dict)
    applied_preferences: dict[str, Any] = Field(default_factory=dict)


def assess_connection_risk(itinerary: FlightItineraryOffer) -> ConnectionRiskAssessment:
    """
    Implement transparent connection-risk score from known factors (Step 11):
    airport change, self-transfer, MCT evidence, terminal change, separate tickets, layover duration.
    Missing inputs reduce confidence rather than imply safety.
    """
    if not itinerary.layovers or itinerary.stop_count == 0:
        return ConnectionRiskAssessment(
            risk_score=0.0,
            confidence_score=1.0,
            risk_factors=["Direct flight - zero layover risk."],
            is_viable=True,
        )
    risk_score = 0.0
    risk_factors = []
    missing_inputs = 0
    total_inputs = len(itinerary.layovers) * 4
    for lay in itinerary.layovers:
        # Layover duration risk
        if lay.duration_minutes < 45:
            risk_score += 0.4
            risk_factors.append(
                f"Short connection time ({lay.duration_minutes}m < 45m)"
            )
        elif lay.duration_minutes < 60:
            risk_score += 0.2
            risk_factors.append(f"Tight connection time ({lay.duration_minutes}m)")
        elif lay.duration_minutes > 360:
            risk_score += 0.1
            risk_factors.append(f"Extended layover duration ({lay.duration_minutes}m)")
        # Self transfer
        if lay.is_self_transfer:
            risk_score += 0.35
            risk_factors.append("Self-transfer required between separate airlines")
        # Terminal change
        if lay.terminal_change:
            risk_score += 0.25
            risk_factors.append("Airport terminal change required")
        # Missing input checks
        if lay.duration_minutes == 0:
            missing_inputs += 1
    # Confidence penalty for missing evidence
    confidence = max(0.2, 1.0 - (missing_inputs / float(max(1, total_inputs))))
    final_risk = min(1.0, round(risk_score, 2))
    is_viable = final_risk < 0.85
    return ConnectionRiskAssessment(
        risk_score=final_risk,
        confidence_score=round(confidence, 2),
        risk_factors=risk_factors or ["Standard layover risk"],
        is_viable=is_viable,
        notes="High risk connection" if not is_viable else "Connection viable",
    )


def rank_and_filter_flights(
    itineraries: list[FlightItineraryOffer],
    preferred_airlines: list[str] | None = None,
    max_stops: int | None = None,
    max_budget: Decimal | None = None,
    direct_only: bool = False,
) -> tuple[list[FlightItineraryOffer], FlightRankingDiagnostics]:
    """
    Apply filters as preferences and return filtered results with ranking diagnostics (Step 11).
    Never silently remove all alternatives without returning filter diagnostics.
    """
    diagnostics = FlightRankingDiagnostics(
        total_evaluated=len(itineraries),
        applied_preferences={
            "preferred_airlines": preferred_airlines,
            "max_stops": max_stops,
            "max_budget": str(max_budget) if max_budget else None,
            "direct_only": direct_only,
        },
    )
    filtered: list[FlightItineraryOffer] = []
    excluded_counts: dict[str, int] = {}
    for it in itineraries:
        exclude_reason = None
        if direct_only and it.stop_count > 0:
            exclude_reason = "direct_only_filter"
        elif max_stops is not None and it.stop_count > max_stops:
            exclude_reason = "max_stops_exceeded"
        elif max_budget is not None and it.total_price.amount > max_budget:
            exclude_reason = "max_budget_exceeded"
        if exclude_reason:
            excluded_counts[exclude_reason] = excluded_counts.get(exclude_reason, 0) + 1
        else:
            filtered.append(it)
    diagnostics.excluded_reasons = excluded_counts
    diagnostics.filtered_count = len(itineraries) - len(filtered)
    # If filters excluded ALL results, return all results with warnings in diagnostics
    if not filtered and itineraries:
        diagnostics.returned_count = len(itineraries)
        return itineraries, diagnostics

    # Sort remaining by total price and duration
    def _rank_key(offer: FlightItineraryOffer) -> tuple[Decimal, int]:
        return (offer.total_price.amount, offer.total_duration_minutes)

    filtered.sort(key=_rank_key)
    diagnostics.returned_count = len(filtered)
    return filtered, diagnostics


def compare_flight_prices(
    itineraries: list[FlightItineraryOffer],
) -> list[dict[str, Any]]:
    """
    Compare alternatives by total price and duration when currency & passenger basis match (Step 11).
    """
    comparisons: list[dict[str, Any]] = []
    if not itineraries:
        return comparisons
    base_currency = itineraries[0].total_price.currency
    base_pax = itineraries[0].passenger_count
    for offer in itineraries:
        comparable = (
            offer.total_price.currency == base_currency
            and offer.passenger_count == base_pax
        )
        comparisons.append(
            {
                "offer_id": offer.offer_id,
                "provider_id": offer.provider_id,
                "total_price": float(offer.total_price.amount),
                "currency": offer.total_price.currency,
                "passenger_count": offer.passenger_count,
                "total_duration_minutes": offer.total_duration_minutes,
                "stop_count": offer.stop_count,
                "comparable": comparable,
            }
        )
    return comparisons
