"""
Activity Normalization, Deduplication, and Scheduling Constraint Extraction (Step 18).
Standardizes provider activity objects, enforces evidence-only classifications,
deduplicates across providers based on coordinates/title similarity, and exports scheduling constraints.
"""

import difflib
import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from services.activities_service.contracts import ActivitySchedulingConstraint
from services.common.provider_models import (
    ActivityEntity,
    ActivityOpeningHours,
    ActivityTicketPrice,
    IndoorOutdoorClassification,
    ReservationRequirement,
)


def calculate_haversine_distance(
    lat1: float | None, lon1: float | None, lat2: float | None, lon2: float | None
) -> float:
    """Calculate Haversine distance in kilometers between two coordinates."""
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return float("inf")
    r = 6371.0  # Earth radius in km
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def normalize_title(title: str) -> str:
    """Normalize activity title for similarity comparison."""
    t = title.lower()
    t = re.sub(r"[^\w\s]", "", t)
    return " ".join(t.split())


def calculate_title_similarity(t1: str, t2: str) -> float:
    """Calculate sequence similarity ratio between two titles."""
    norm1 = normalize_title(t1)
    norm2 = normalize_title(t2)
    if not norm1 or not norm2:
        return 0.0
    return difflib.SequenceMatcher(None, norm1, norm2).ratio()


def validate_booking_url(url: Any) -> str | None:
    """Verify booking URL is source-provided verbatim and safe to display (https://)."""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if cleaned.startswith("https://"):
        return cleaned
    return None


def normalize_reservation_status(raw: Any) -> ReservationRequirement:
    """Normalize reservation state strictly to explicit enum values; unknown stays UNKNOWN."""
    if not raw or not isinstance(raw, str):
        return ReservationRequirement.UNKNOWN
    val = raw.lower().strip()
    if "required" in val or "mandatory" in val:
        return ReservationRequirement.RESERVATION_REQUIRED
    if "recommended" in val or "suggested" in val:
        return ReservationRequirement.RESERVATION_RECOMMENDED
    if "walk_in" in val or "walkin" in val or "no_reservation" in val:
        return ReservationRequirement.WALK_IN_POSSIBLE
    return ReservationRequirement.UNKNOWN


def normalize_indoor_outdoor(
    raw: Any, category: str = ""
) -> IndoorOutdoorClassification:
    """Classify indoor/outdoor only from explicit provider metadata or OSM tags; unknown stays UNKNOWN."""
    combined = f"{raw or ''} {category}".lower().strip()
    if not combined:
        return IndoorOutdoorClassification.UNKNOWN
    if (
        "indoor" in combined
        or "museum" in combined
        or "gallery" in combined
        or "aquarium" in combined
    ):
        return IndoorOutdoorClassification.INDOOR
    if (
        "outdoor" in combined
        or "park" in combined
        or "trail" in combined
        or "hiking" in combined
    ):
        return IndoorOutdoorClassification.OUTDOOR
    if "mixed" in combined or "theme_park" in combined:
        return IndoorOutdoorClassification.MIXED
    return IndoorOutdoorClassification.UNKNOWN


def parse_ticket_prices(raw_prices: Any) -> list[ActivityTicketPrice]:
    """Parse structured ticket pricing list; unknown price remains empty list (never 0)."""
    if not isinstance(raw_prices, list):
        return []
    prices: list[ActivityTicketPrice] = []
    for entry in raw_prices:
        if isinstance(entry, dict):
            amt = entry.get("amount")
            if amt is not None:
                try:
                    dec_amt = Decimal(str(amt))
                    prices.append(
                        ActivityTicketPrice(
                            amount=dec_amt,
                            currency=str(entry.get("currency", "USD")).upper(),
                            age_group=str(entry.get("age_group", "general")).lower(),
                            ticket_type=entry.get("ticket_type"),
                            valid_for_date=entry.get("valid_for_date"),
                        )
                    )
                except (InvalidOperation, TypeError, ValueError):
                    pass
    return prices


def parse_opening_hours(raw_hours: Any) -> list[ActivityOpeningHours]:
    """Parse structured opening hours intervals; unknown hours remain empty list."""
    if not isinstance(raw_hours, list):
        return []
    intervals: list[ActivityOpeningHours] = []
    for entry in raw_hours:
        if isinstance(entry, dict):
            day = entry.get("day_of_week", 0)
            open_t = entry.get("open_time")
            close_t = entry.get("close_time")
            if open_t and close_t:
                intervals.append(
                    ActivityOpeningHours(
                        day_of_week=day,
                        open_time=str(open_t),
                        close_time=str(close_t),
                        holiday_exceptions=entry.get("holiday_exceptions"),
                        closure_notes=entry.get("closure_notes"),
                    )
                )
    return intervals


def normalize_activity_entity(raw: dict[str, Any], provider_id: str) -> ActivityEntity:
    """
    Normalize raw activity payload into a standardized ActivityEntity DTO (Step 18).
    Enforces evidence-only fields (family/accessibility default None), Decimal prices,
    safe booking URLs, and local-time opening intervals.
    """
    ext_id = raw.get("external_id") or raw.get("place_id") or raw.get("id")
    title = str(raw.get("title") or raw.get("name") or "Unnamed Activity").strip()
    act_id = str(
        raw.get("activity_id")
        or f"act_{provider_id}_{ext_id or title.replace(' ', '_')}"
    )

    family_suitable: bool | None = None
    if "family_suitable" in raw and raw["family_suitable"] is not None:
        family_suitable = bool(raw["family_suitable"])
    elif "is_family_friendly" in raw and raw["is_family_friendly"] is not None:
        family_suitable = bool(raw["is_family_friendly"])

    accessible: bool | None = None
    if "accessible" in raw and raw["accessible"] is not None:
        accessible = bool(raw["accessible"])
    elif "wheelchair" in raw and raw["wheelchair"] is not None:
        wheelchair_val = str(raw["wheelchair"]).lower()
        if wheelchair_val in ("yes", "true", "1", "full", "limited"):
            accessible = True
        elif wheelchair_val in ("no", "false", "0"):
            accessible = False

    duration_mins: int | None = None
    raw_dur = raw.get("duration_minutes") or raw.get("duration")
    if raw_dur is not None:
        try:
            duration_mins = int(raw_dur)
        except (ValueError, TypeError):
            try:
                duration_mins = int(float(raw_dur) * 60)
            except (ValueError, TypeError):
                pass

    ticket_prices = parse_ticket_prices(raw.get("ticket_prices"))
    opening_hours = parse_opening_hours(raw.get("opening_hours"))
    booking_url = validate_booking_url(raw.get("booking_url"))
    res_status = normalize_reservation_status(raw.get("reservation_status"))
    in_out = normalize_indoor_outdoor(
        raw.get("indoor_outdoor"), raw.get("category", "")
    )

    prov_ref = f"{provider_id}:{ext_id or title}"
    existing_refs = raw.get("provenance_refs", [])
    refs = list(existing_refs) if isinstance(existing_refs, list) else []
    if prov_ref not in refs:
        refs.append(prov_ref)

    return ActivityEntity(
        activity_id=act_id,
        provider_id=provider_id,
        external_id=str(ext_id) if ext_id else None,
        place_id=str(raw.get("place_id")) if raw.get("place_id") else None,
        title=title,
        category=str(raw.get("category", "general")).lower(),
        description=raw.get("description"),
        latitude=float(raw["latitude"]) if raw.get("latitude") is not None else None,
        longitude=float(raw["longitude"]) if raw.get("longitude") is not None else None,
        local_timezone=raw.get("local_timezone", "UTC"),
        duration_minutes=duration_mins,
        opening_hours=opening_hours,
        ticket_prices=ticket_prices,
        reservation_status=res_status,
        booking_url=booking_url,
        family_suitable=family_suitable,
        accessible=accessible,
        indoor_outdoor=in_out,
        rating=float(raw["rating"]) if raw.get("rating") is not None else None,
        review_count=int(raw["review_count"])
        if raw.get("review_count") is not None
        else None,
        provenance_refs=refs,
        is_official=bool(raw.get("is_official", False)),
    )


def deduplicate_activities(activities: list[ActivityEntity]) -> list[ActivityEntity]:
    """
    Deduplicate activities across providers (Step 18).
    Merges duplicate activities on exact (provider_id, external_id) / place_id match
    or normalized title similarity >= 0.88 within <= 150m (0.15km) Haversine distance.
    Retains all contributing sources in provenance_refs, giving Inventory/Civic precedence over UGC.
    """
    if not activities:
        return []

    deduped: list[ActivityEntity] = []

    for act in activities:
        matched = False
        for i, existing in enumerate(deduped):
            exact_match = (
                act.place_id and existing.place_id and act.place_id == existing.place_id
            ) or (
                act.external_id
                and existing.external_id
                and act.provider_id == existing.provider_id
                and act.external_id == existing.external_id
            )

            dist_km = calculate_haversine_distance(
                act.latitude, act.longitude, existing.latitude, existing.longitude
            )
            title_sim = calculate_title_similarity(act.title, existing.title)
            geo_match = dist_km <= 0.15 and title_sim >= 0.88

            if exact_match or geo_match:
                matched = True
                merged_refs = list(set(existing.provenance_refs + act.provenance_refs))

                is_act_authoritative = act.is_official or act.provider_id in (
                    "viator_experiences_mcp",
                    "peek_mcp",
                    "google_places_new_mcp",
                    "osm_overpass_mcp",
                    "us_nps_mcp",
                )
                is_exist_authoritative = (
                    existing.is_official
                    or existing.provider_id
                    in (
                        "viator_experiences_mcp",
                        "peek_mcp",
                        "google_places_new_mcp",
                        "osm_overpass_mcp",
                        "us_nps_mcp",
                    )
                )

                if is_act_authoritative and not is_exist_authoritative:
                    primary = act
                    secondary = existing
                else:
                    primary = existing
                    secondary = act

                merged_entity = ActivityEntity(
                    activity_id=primary.activity_id,
                    provider_id=primary.provider_id,
                    external_id=primary.external_id or secondary.external_id,
                    place_id=primary.place_id or secondary.place_id,
                    title=primary.title,
                    category=primary.category
                    if primary.category != "general"
                    else secondary.category,
                    description=primary.description or secondary.description,
                    latitude=primary.latitude
                    if primary.latitude is not None
                    else secondary.latitude,
                    longitude=primary.longitude
                    if primary.longitude is not None
                    else secondary.longitude,
                    local_timezone=primary.local_timezone or secondary.local_timezone,
                    duration_minutes=primary.duration_minutes
                    or secondary.duration_minutes,
                    opening_hours=primary.opening_hours or secondary.opening_hours,
                    ticket_prices=primary.ticket_prices or secondary.ticket_prices,
                    reservation_status=primary.reservation_status
                    if primary.reservation_status != ReservationRequirement.UNKNOWN
                    else secondary.reservation_status,
                    booking_url=primary.booking_url or secondary.booking_url,
                    family_suitable=primary.family_suitable
                    if primary.family_suitable is not None
                    else secondary.family_suitable,
                    accessible=primary.accessible
                    if primary.accessible is not None
                    else secondary.accessible,
                    indoor_outdoor=primary.indoor_outdoor
                    if primary.indoor_outdoor != IndoorOutdoorClassification.UNKNOWN
                    else secondary.indoor_outdoor,
                    rating=primary.rating or secondary.rating,
                    review_count=max(
                        primary.review_count or 0, secondary.review_count or 0
                    )
                    or None,
                    provenance_refs=merged_refs,
                    is_official=primary.is_official or secondary.is_official,
                )
                deduped[i] = merged_entity
                break

        if not matched:
            deduped.append(act)

    return deduped


def extract_scheduling_constraints(
    activities: list[ActivityEntity],
) -> list[ActivitySchedulingConstraint]:
    """
    Extract structured constraints (duration, opening hours, reservation status, indoor/outdoor)
    for synthesis_service to schedule activities against trip dates/weather without parsing prose (Step 18).
    """
    constraints: list[ActivitySchedulingConstraint] = []
    for act in activities:
        intervals = [
            {
                "day_of_week": oh.day_of_week,
                "open_time": oh.open_time,
                "close_time": oh.close_time,
                "holiday_exceptions": oh.holiday_exceptions,
                "closure_notes": oh.closure_notes,
            }
            for oh in act.opening_hours
        ]
        constraints.append(
            ActivitySchedulingConstraint(
                activity_id=act.activity_id,
                duration_minutes=act.duration_minutes,
                opening_intervals=intervals,
                reservation_status=act.reservation_status,
                indoor_outdoor=act.indoor_outdoor,
            )
        )
    return constraints
