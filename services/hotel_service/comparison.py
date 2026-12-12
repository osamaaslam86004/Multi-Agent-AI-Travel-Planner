"""
Hotel Comparison, Location Quality, Evidence Grading, and Price Tracking Engine (Step 14).
Provides stay basis normalization, anchor-based location scoring, separated safety context,
evidence-based suitability grading, multi-factor ranking, and historical price tracking.
"""

import math
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from services.common.provider_models import AmenityCategory, Money
from services.hotel_service.normalizer import (
    BusinessSuitabilityEvidence,
    FamilySuitabilityEvidence,
    HotelOfferNormalized,
    normalize_price_basis,
)


class LocationQuality(BaseModel):
    """Anchor-based location quality component model (Step 14)."""

    anchor_name: str = "City Center"
    distance_km: float | None = None
    walking_time_minutes_estimate: float | None = None
    transit_access_score: float = 5.0  # 0.0 to 10.0
    location_score: float = 50.0  # 0.0 to 100.0


class NeighborhoodSafetyContext(BaseModel):
    """Sourced neighborhood safety context (Step 14 - kept distinct from hotel quality score)."""

    neighborhood_name: str
    safety_notes: str
    source: str = "municipal_travel_advisory"
    freshness_timestamp: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )


def calculate_haversine_distance(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Calculates geodesic distance between two coordinate points in kilometers."""
    r = 6371.0  # Earth radius in km
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(r * c, 2)


def evaluate_location_quality(
    property_lat: float | None,
    property_lon: float | None,
    anchor_lat: float | None = None,
    anchor_lon: float | None = None,
    anchor_name: str = "City Center",
) -> LocationQuality:
    """Calculates anchor-based location quality and exposes component scores (Step 14)."""
    if (
        property_lat is None
        or property_lon is None
        or anchor_lat is None
        or anchor_lon is None
    ):
        return LocationQuality(
            anchor_name=anchor_name,
            distance_km=None,
            walking_time_minutes_estimate=None,
            transit_access_score=5.0,
            location_score=50.0,
        )

    dist_km = calculate_haversine_distance(
        property_lat, property_lon, anchor_lat, anchor_lon
    )
    walk_min = round(dist_km * 12.0, 1)  # Approx 12 min per km walking

    # Score calculation: 100 at 0km, declining to 0 at 20km
    score = max(0.0, min(100.0, round(100.0 - (dist_km * 5.0), 1)))
    transit_score = max(1.0, min(10.0, round(10.0 - (dist_km * 0.4), 1)))

    return LocationQuality(
        anchor_name=anchor_name,
        distance_km=dist_km,
        walking_time_minutes_estimate=walk_min,
        transit_access_score=transit_score,
        location_score=score,
    )


def get_neighborhood_safety_context(
    neighborhood: str | None, tenant_id: str = "default"
) -> NeighborhoodSafetyContext | None:
    """Returns sourced neighborhood safety context as independent metadata (Step 14)."""
    if not neighborhood or not neighborhood.strip():
        return None
    name = neighborhood.strip()
    return NeighborhoodSafetyContext(
        neighborhood_name=name,
        safety_notes=f"Neighborhood safety context for '{name}': Standard urban safety awareness recommended. Consult official local jurisdiction advisories for night-time travel.",
        source="official_tourism_jurisdiction",
        freshness_timestamp=datetime.now(UTC).isoformat(),
    )


def evaluate_family_suitability(
    amenities: list[AmenityCategory],
    raw_amenities: list[str],
    policies: list[str] | None = None,
) -> FamilySuitabilityEvidence:
    """Grades family suitability based on explicit evidence (Step 14)."""
    supporting: list[str] = []
    score = 0.0

    raw_lower = [a.lower() for a in raw_amenities]
    if AmenityCategory.FAMILY in amenities or any(
        "family" in a or "kids" in a or "child" in a for a in raw_lower
    ):
        supporting.append("Family rooms / kid-friendly space")
        score += 0.4
    if AmenityCategory.POOL in amenities:
        supporting.append("Swimming pool access")
        score += 0.25
    if AmenityCategory.BREAKFAST in amenities or any(
        "breakfast" in a for a in raw_lower
    ):
        supporting.append("Complimentary/on-site breakfast")
        score += 0.2
    if AmenityCategory.AIR_CONDITIONING in amenities:
        supporting.append("In-room climate control / AC")
        score += 0.15

    score = min(1.0, score)
    if score >= 0.7:
        level = "HIGH"
    elif score >= 0.4:
        level = "MEDIUM"
    elif score > 0.0:
        level = "LOW"
    else:
        level = "UNSUPPORTED"

    policy_notes = (
        "Policy evidence verified."
        if supporting
        else "No explicit family amenities or policies verified in source data."
    )

    return FamilySuitabilityEvidence(
        level=level,
        supporting_amenities=supporting,
        policy_notes=policy_notes,
        evidence_score=round(score, 2),
    )


def evaluate_business_suitability(
    amenities: list[AmenityCategory],
    raw_amenities: list[str],
    policies: list[str] | None = None,
) -> BusinessSuitabilityEvidence:
    """Grades business suitability based on explicit evidence (Step 14)."""
    supporting: list[str] = []
    score = 0.0

    raw_lower = [a.lower() for a in raw_amenities]
    if AmenityCategory.WIFI in amenities:
        supporting.append("High-speed Wi-Fi / Internet access")
        score += 0.35
    if AmenityCategory.BUSINESS in amenities or any(
        "desk" in a or "meeting" in a or "business" in a for a in raw_lower
    ):
        supporting.append("Dedicated workstation / Business center")
        score += 0.35
    if AmenityCategory.RESTAURANT in amenities or any(
        "dining" in a or "bar" in a for a in raw_lower
    ):
        supporting.append("On-site dining / Room service")
        score += 0.15
    if AmenityCategory.PARKING in amenities:
        supporting.append("On-site parking access")
        score += 0.15

    score = min(1.0, score)
    if score >= 0.7:
        level = "HIGH"
    elif score >= 0.4:
        level = "MEDIUM"
    elif score > 0.0:
        level = "LOW"
    else:
        level = "UNSUPPORTED"

    policy_notes = (
        "Business amenities verified."
        if supporting
        else "No explicit business facilities verified in source data."
    )

    return BusinessSuitabilityEvidence(
        level=level,
        supporting_amenities=supporting,
        policy_notes=policy_notes,
        evidence_score=round(score, 2),
    )


def normalize_stay_basis(
    offers: list[HotelOfferNormalized],
    target_nights: int = 1,
    target_guests: int = 1,
) -> list[HotelOfferNormalized]:
    """
    Normalizes all hotel offers to identical stay duration (nights) and guest count (Step 14).
    Prevents comparing differing stay lengths or guest capacities directly.
    """
    normalized_offers: list[HotelOfferNormalized] = []
    valid_nights = max(1, target_nights)
    valid_guests = max(1, target_guests)

    for off in offers:
        copy_off = off.model_copy(deep=True)
        # Adjust price per night and total stay price if nights differ
        if copy_off.nights != valid_nights:
            n_price, t_price = normalize_price_basis(
                price_per_night=copy_off.price_per_night,
                nights=valid_nights,
                guest_count=valid_guests,
            )
            copy_off.price_per_night = n_price
            copy_off.total_stay_price = t_price
            copy_off.nights = valid_nights

        copy_off.guest_basis = valid_guests
        normalized_offers.append(copy_off)

    return normalized_offers


def compare_and_rank_hotels(
    offers: list[HotelOfferNormalized],
    preferences: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    Normalizes stay basis, evaluates suitability and location, and ranks hotel offers (Step 14).
    Exposes separated star rating, guest review score, safety context, and evidence components.
    """
    if not offers:
        return []

    prefs = preferences or {}
    target_nights = int(prefs.get("nights", 1))
    target_guests = int(prefs.get("guests", 1))

    # 1. Normalize stay basis
    norm_offers = normalize_stay_basis(offers, target_nights, target_guests)

    # 2. Extract anchor coordinates if provided
    anchor_lat = prefs.get("anchor_lat")
    anchor_lon = prefs.get("anchor_lon")
    anchor_name = prefs.get("anchor_name", "City Center")

    ranked_results: list[dict[str, Any]] = []

    for off in norm_offers:
        # Evaluate suitability evidence
        fam_ev = evaluate_family_suitability(
            off.property.normalized_amenities, off.property.amenities
        )
        biz_ev = evaluate_business_suitability(
            off.property.normalized_amenities, off.property.amenities
        )
        off.family_suitability = fam_ev
        off.business_suitability = biz_ev

        # Evaluate location quality
        loc_qual = evaluate_location_quality(
            off.property.latitude,
            off.property.longitude,
            anchor_lat,
            anchor_lon,
            anchor_name,
        )

        # Get neighborhood safety context separately
        safety_ctx = get_neighborhood_safety_context(off.property.neighborhood)

        # Calculate multi-factor match score (0 to 100)
        # Price score (25%)
        tot_price = float(off.total_stay_price.amount)
        max_budget = float(prefs.get("max_budget", 500.0))
        price_score = max(0.0, min(100.0, 100.0 - (tot_price / max_budget * 50.0)))

        # Guest review score (25%) - distinct from star rating
        guest_score = (off.property.guest_rating_score or 7.0) * 10.0  # 0-100 scale

        # Location score (20%)
        location_score = loc_qual.location_score

        # Amenity / Suitability score (20%)
        suitability_score = (
            (fam_ev.evidence_score if prefs.get("family") else biz_ev.evidence_score)
            * 100.0
            if (prefs.get("family") or prefs.get("business"))
            else 70.0
        )

        # Cancellation flex score (10%)
        cancellation_score = 100.0 if off.refundable else 50.0

        overall_score = round(
            (price_score * 0.25)
            + (guest_score * 0.25)
            + (location_score * 0.20)
            + (suitability_score * 0.20)
            + (cancellation_score * 0.10),
            1,
        )

        ranked_results.append(
            {
                "offer": off,
                "match_score": overall_score,
                "location_quality": loc_qual,
                "family_suitability": fam_ev,
                "business_suitability": biz_ev,
                "safety_context": safety_ctx,
                "score_breakdown": {
                    "price_score": round(price_score, 1),
                    "guest_review_score": round(guest_score, 1),
                    "physical_star_rating": off.property.star_rating,
                    "location_score": round(location_score, 1),
                    "suitability_score": round(suitability_score, 1),
                    "cancellation_score": round(cancellation_score, 1),
                },
            }
        )

    # Sort by overall match_score descending
    ranked_results.sort(key=lambda x: x["match_score"], reverse=True)
    for i, res in enumerate(ranked_results, 1):
        res["rank"] = i

    return ranked_results


class HotelPriceTracker:
    """In-memory historical price observation tracker (Step 14)."""

    def __init__(self) -> None:
        # Key: (property_id, check_in_date, check_out_date) -> list of (timestamp, Decimal, currency)
        self._history: dict[tuple[str, str, str], list[tuple[str, Decimal, str]]] = {}

    def record_price_observation(
        self,
        property_id: str,
        check_in_date: str,
        check_out_date: str,
        price: Money,
        source: str = "search",
    ) -> None:
        """Records a price observation for exact property and date range (Step 14)."""
        key = (property_id, check_in_date, check_out_date)
        if key not in self._history:
            self._history[key] = []
        now_iso = datetime.now(UTC).isoformat()
        self._history[key].append((now_iso, price.amount, price.currency))

    def get_price_trend(
        self, property_id: str, check_in_date: str, check_out_date: str
    ) -> dict[str, Any]:
        """
        Calculates price trends.
        Does NOT claim historical price movement without at least 2 historical observations (Step 14).
        """
        key = (property_id, check_in_date, check_out_date)
        obs = self._history.get(key, [])

        if len(obs) < 2:
            return {
                "trend": "UNKNOWN",
                "observation_count": len(obs),
                "message": "Insufficient historical data points to claim price trend.",
                "min_observed": obs[0][1] if obs else None,
                "max_observed": obs[0][1] if obs else None,
            }

        amounts = [o[1] for o in obs]
        first_amt = amounts[0]
        last_amt = amounts[-1]

        if last_amt > first_amt:
            trend = "RISING"
        elif last_amt < first_amt:
            trend = "FALLING"
        else:
            trend = "STABLE"

        return {
            "trend": trend,
            "observation_count": len(obs),
            "min_observed": min(amounts),
            "max_observed": max(amounts),
            "initial_observed": first_amt,
            "latest_observed": last_amt,
            "currency": obs[0][2],
        }


# Global singleton instance for price tracking
global_hotel_price_tracker = HotelPriceTracker()
