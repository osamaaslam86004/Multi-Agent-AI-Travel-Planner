"""
Hotel Result Normalizer for Phase 5.2 Hotel Agent Expansion (Step 13 & Step 14).
Normalizes raw provider responses (MCP outputs, web search snippets, structured dicts)
into typed, validated, currency-normalized HotelOfferNormalized models.
"""

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from services.common.provider_models import AmenityCategory, Money


class HotelProperty(BaseModel):
    """Normalized hotel property entity model (Step 13)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    property_id: str = Field(default_factory=lambda: f"prop_{uuid.uuid4().hex[:10]}")
    property_name: str
    property_type: str = (
        "hotel"  # hotel, resort, aparthotel, hostel, bed_and_breakfast, villa
    )
    address: str | None = None
    locality: str | None = None  # City/Town
    neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    star_rating: float | None = None  # Physical hotel standard (1.0 to 5.0)
    star_rating_source: str | None = None
    guest_rating_score: float | None = (
        None  # Guest satisfaction rating (0.0 to 10.0 scale)
    )
    review_count: int | None = None
    review_source: str | None = None
    review_updated_at: str | None = None
    amenities: list[str] = Field(default_factory=list)
    normalized_amenities: list[AmenityCategory] = Field(default_factory=list)


class FamilySuitabilityEvidence(BaseModel):
    """Evidence-based family suitability model (Step 13 & Step 14)."""

    level: str = "UNSUPPORTED"  # HIGH, MEDIUM, LOW, UNSUPPORTED
    supporting_amenities: list[str] = Field(default_factory=list)
    policy_notes: str | None = None
    evidence_score: float = 0.0  # 0.0 to 1.0


class BusinessSuitabilityEvidence(BaseModel):
    """Evidence-based business suitability model (Step 13 & Step 14)."""

    level: str = "UNSUPPORTED"  # HIGH, MEDIUM, LOW, UNSUPPORTED
    supporting_amenities: list[str] = Field(default_factory=list)
    policy_notes: str | None = None
    evidence_score: float = 0.0  # 0.0 to 1.0


class HotelOfferNormalized(BaseModel):
    """Normalized hotel offer response model (Step 13)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    offer_id: str = Field(default_factory=lambda: f"off_{uuid.uuid4().hex[:12]}")
    property: HotelProperty
    provider_id: str = "duckduckgo_mcp"
    provider_name: str = "DuckDuckGo MCP Hotel Provider"
    room_type: str = "standard"
    max_occupancy: int = 2
    guest_basis: int = 1
    bed_type: str | None = None
    accessible_room_features: list[str] = Field(default_factory=list)
    price_per_night: Money
    total_stay_price: Money
    taxes_and_fees: Money | None = None
    included_services: list[str] = Field(default_factory=list)
    check_in_date: str | None = None
    check_out_date: str | None = None
    nights: int = 1
    availability_status: str = "unverified"  # available, limited, sold_out, unverified
    verified_at: str | None = None
    offer_expires_at: str | None = None
    cancellation_policy: str | None = None
    refundable: bool | None = None  # None if unknown; do not guess
    payment_policy: str = "unknown"  # pay_at_property, prepay, unknown
    family_suitability: FamilySuitabilityEvidence = Field(
        default_factory=FamilySuitabilityEvidence
    )
    business_suitability: BusinessSuitabilityEvidence = Field(
        default_factory=BusinessSuitabilityEvidence
    )
    accessibility_features: list[str] = Field(default_factory=list)
    accessibility_status: str = "unknown"  # verified, partially_supported, unknown
    source_reference: str | None = None
    data_status: str = "degraded"  # verified, estimated, degraded
    is_estimate: bool = True
    warnings: list[str] = Field(default_factory=list)
    raw_payload: dict[str, Any] | None = None


def normalize_amenity_category(raw_amenity: str) -> AmenityCategory:
    """Maps a raw amenity string to a normalized AmenityCategory enum."""
    val = raw_amenity.lower().strip()
    if any(
        w in val
        for w in ["wheelchair", "accessible", "disability", "braille", "elevator"]
    ):
        return AmenityCategory.ACCESSIBILITY
    if any(w in val for w in ["wifi", "wi-fi", "internet", "broadband"]):
        return AmenityCategory.WIFI
    if any(w in val for w in ["park", "garage", "valet"]):
        return AmenityCategory.PARKING
    if any(w in val for w in ["pool", "swim"]):
        return AmenityCategory.POOL
    if any(w in val for w in ["spa", "sauna", "massage", "wellness"]):
        return AmenityCategory.SPA
    if any(w in val for w in ["gym", "fitness", "workout", "exercise"]):
        return AmenityCategory.GYM
    if any(w in val for w in ["restaurant", "dining", "bistro", "bar", "cafe"]):
        return AmenityCategory.RESTAURANT
    if any(
        w in val for w in ["air conditioning", "climate control", "a/c"]
    ) or re.search(r"\bac\b", val):
        return AmenityCategory.AIR_CONDITIONING
    if any(w in val for w in ["family", "child", "kids", "crib", "baby"]):
        return AmenityCategory.FAMILY
    if any(
        w in val for w in ["business", "meeting", "desk", "conference", "workstation"]
    ):
        return AmenityCategory.BUSINESS
    if any(w in val for w in ["pet", "dog", "cat"]):
        return AmenityCategory.PET_FRIENDLY
    if any(w in val for w in ["breakfast", "buffet", "morning meal"]):
        return AmenityCategory.BREAKFAST
    return AmenityCategory.OTHER


def normalize_amenities(
    raw_amenities: list[str],
) -> tuple[list[str], list[AmenityCategory]]:
    """Normalizes raw amenity strings into cleaned strings and unique AmenityCategory enums."""
    cleaned: list[str] = []
    categories: list[AmenityCategory] = []
    for item in raw_amenities:
        s = item.strip()
        if s:
            cleaned.append(s)
            cat = normalize_amenity_category(s)
            if cat not in categories:
                categories.append(cat)
    return cleaned, categories


def calculate_stay_duration(check_in: str | None, check_out: str | None) -> int:
    """Calculates number of nights stay from ISO check-in and check-out dates."""
    if not check_in or not check_out:
        return 1
    try:
        d1 = datetime.fromisoformat(check_in.split("T")[0])
        d2 = datetime.fromisoformat(check_out.split("T")[0])
        delta = (d2 - d1).days
        return max(1, delta)
    except Exception:  # noqa: BLE001
        return 1


def normalize_price_basis(
    price_per_night: Money,
    total_stay_price: Money | None = None,
    nights: int = 1,
    guest_count: int = 1,
) -> tuple[Money, Money]:
    """
    Ensures nightly price and total stay price are mathematically consistent (Step 14).
    Calculates missing values while preserving ISO currency code.
    """
    valid_nights = max(1, nights)
    currency = price_per_night.currency
    nightly_amt = price_per_night.amount
    if total_stay_price is not None:
        total_amt = total_stay_price.amount
        curr_total = total_stay_price.currency
        if total_amt > 0 and (nightly_amt <= 0 or nightly_amt is None):
            nightly_amt = Decimal(str(round(float(total_amt) / valid_nights, 2)))
        elif nightly_amt > 0 and total_amt <= 0:
            total_amt = Decimal(str(round(float(nightly_amt) * valid_nights, 2)))
        currency = curr_total or currency
    else:
        total_amt = Decimal(str(round(float(nightly_amt) * valid_nights, 2)))
    norm_nightly = Money(amount=Decimal(str(nightly_amt)), currency=currency)
    norm_total = Money(amount=Decimal(str(total_amt)), currency=currency)
    return norm_nightly, norm_total


def extract_star_rating_and_guest_score(
    text: str,
) -> tuple[float | None, float | None, int | None]:
    """
    Separates physical star rating (1-5 stars) from guest review score (0-10) and review count (Step 14).
    """
    star_rating: float | None = None
    guest_score: float | None = None
    review_count: int | None = None
    # Star rating pattern e.g. "5-Star", "4 star", "4.5 stars"
    star_match = re.search(r"(\b[1-5](?:\.[0-5])?)\s*-?\s*star", text, re.IGNORECASE)
    if star_match:
        try:
            star_rating = float(star_match.group(1))
        except ValueError:
            pass
    # Guest score pattern e.g. "8.5/10", "Rating: 4.8/5", "Score 9.2"
    score_match_10 = re.search(r"(\b[0-9](?:\.[0-9])?)\s*/\s*10", text)
    if score_match_10:
        try:
            guest_score = float(score_match_10.group(1))
        except ValueError:
            pass
    else:
        score_match_5 = re.search(r"(\b[3-5]\.[0-9])\s*/\s*5", text)
        if score_match_5:
            try:
                # Normalize 5-point rating to 10-point scale
                guest_score = round(float(score_match_5.group(1)) * 2.0, 1)
            except ValueError:
                pass
    # Review count pattern e.g. "(1,250 reviews)", "450 reviews"
    rev_match = re.search(r"([\d,]+)\s+reviews?", text, re.IGNORECASE)
    if rev_match:
        try:
            review_count = int(rev_match.group(1).replace(",", ""))
        except ValueError:
            pass
    return star_rating, guest_score, review_count


def parse_raw_hotel_text(
    raw_text: str,
    destination: str,
    provider_id: str = "duckduckgo_mcp",
    provider_name: str = "DuckDuckGo MCP Hotel Provider",
    tenant_id: str = "default",
) -> list[HotelOfferNormalized]:
    """
    Parses search discovery snippets into normalized HotelOfferNormalized objects (Step 12 & 13).
    Marks search snippet findings as estimated/degraded with unverified availability per contract.
    """
    offers: list[HotelOfferNormalized] = []
    now_iso = datetime.now(UTC).isoformat()
    if not raw_text or not raw_text.strip():
        return offers
    # Look for hotel lines or sections in text
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    # Extract prices e.g. "$140 - $220/night" or "$300"
    price_matches = re.findall(r"\$\s*([0-9]+(?:\.[0-9]{2})?)", raw_text)
    found_prices = []
    for pm in price_matches:
        try:
            found_prices.append(Decimal(pm))
        except InvalidOperation:
            pass
    # If lines contain numbered lists or specific hotel names
    hotel_blocks: list[tuple[str, Decimal, str]] = []
    for line in lines:
        if any(
            keyword in line.lower()
            for keyword in [
                "hotel",
                "resort",
                "aparthotel",
                "inn",
                "suites",
                "stay",
                "grand",
            ]
        ):
            # Extract price for line if any
            lp_match = re.search(r"\$\s*([0-9]+)", line)
            line_price = (
                Decimal(lp_match.group(1))
                if lp_match
                else (found_prices[0] if found_prices else Decimal("180.00"))
            )
            clean_name = re.sub(r"^[0-9]+[\.\)\-]\s*", "", line)
            clean_name = clean_name.split("(")[0].strip()
            if len(clean_name) > 3:
                hotel_blocks.append((clean_name[:60], line_price, line))
    if not hotel_blocks:
        # Create default discovery block from location
        default_name = f"Recommended Accommodations in {destination}"
        default_price = found_prices[0] if found_prices else Decimal("180.00")
        hotel_blocks.append((default_name, default_price, raw_text[:300]))
    for name, price, snippet in hotel_blocks[:5]:
        stars, guest_score, rev_count = extract_star_rating_and_guest_score(snippet)
        raw_am = []
        for am_kw in [
            "Wi-Fi",
            "Pool",
            "Spa",
            "Breakfast",
            "Gym",
            "Air Conditioning",
            "Parking",
            "Restaurant",
        ]:
            if am_kw.lower() in snippet.lower():
                raw_am.append(am_kw)
        clean_am, norm_am = normalize_amenities(raw_am)
        prop = HotelProperty(
            property_name=name,
            property_type="resort" if "resort" in name.lower() else "hotel",
            locality=destination,
            star_rating=stars,
            star_rating_source="search_snippet" if stars else None,
            guest_rating_score=guest_score,
            review_count=rev_count,
            review_source=provider_id if guest_score else None,
            amenities=clean_am,
            normalized_amenities=norm_am,
        )
        nightly, total = normalize_price_basis(
            price_per_night=Money(amount=price, currency="USD"),
            nights=1,
            guest_count=1,
        )
        warnings = [
            "Data derived from search discovery snippet.",
            "Live room availability and exact booking rates must be verified with provider.",
        ]
        offer = HotelOfferNormalized(
            property=prop,
            provider_id=provider_id,
            provider_name=provider_name,
            price_per_night=nightly,
            total_stay_price=total,
            nights=1,
            availability_status="unverified",
            verified_at=now_iso,
            data_status="degraded",
            is_estimate=True,
            source_reference=f"{provider_id}_snippet:{len(snippet)}chars",
            warnings=warnings,
            raw_payload={"snippet": snippet},
        )
        offers.append(offer)
    return offers
