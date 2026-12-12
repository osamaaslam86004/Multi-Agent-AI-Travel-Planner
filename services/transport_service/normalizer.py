"""
Ground Transportation Data Normalizer & Deduplication Module (Step 20 & Phase 5.5).
Provides strict, evidence-based route entity normalization, Haversine spatial matching,
time-window deduplication, explicit cost basis parsing, traffic timestamp guardrails,
and non-binding scheduling constraint extraction.
"""

import logging
import math
from datetime import datetime
from decimal import Decimal
from typing import Any

from services.common.provider_models import (
    CostBasis,
    FareStatus,
    RouteStep,
    TransportCost,
    TransportMode,
    TransportRouteEntity,
)
from services.transport_service.contracts import TransportSchedulingConstraint

logger = logging.getLogger("travelbrain.transport_normalizer")


def calculate_haversine_distance(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Calculates the great-circle distance between two points on Earth in meters."""
    r = 6371000.0  # Earth radius in meters
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return r * c


def normalize_transport_route(
    raw: dict[str, Any], provider_id: str, default_mode: str = "public_transit"
) -> TransportRouteEntity:
    """Normalizes raw provider payload into a typed TransportRouteEntity (Step 20)."""
    route_id = str(
        raw.get("route_id") or f"route_{provider_id}_{hash(str(raw)) & 0xFFFFFFFF}"
    )
    mode_str = str(raw.get("mode") or default_mode).lower()
    try:
        mode_enum = TransportMode(mode_str)
    except ValueError:
        mode_enum = TransportMode.PUBLIC_TRANSIT

    origin = str(raw.get("origin") or "Unknown")
    destination = str(raw.get("destination") or "Unknown")

    origin_lat = raw.get("origin_lat")
    origin_lng = raw.get("origin_lng")
    destination_lat = raw.get("destination_lat")
    destination_lng = raw.get("destination_lng")

    distance_meters = raw.get("distance_meters")
    if distance_meters is not None:
        try:
            distance_meters = int(distance_meters)
        except (ValueError, TypeError):
            distance_meters = None

    duration_seconds = raw.get("duration_seconds")
    if duration_seconds is not None:
        try:
            duration_seconds = int(duration_seconds)
        except (ValueError, TypeError):
            duration_seconds = None

    departure_at = raw.get("departure_at")
    arrival_at = raw.get("arrival_at")
    departure_local = raw.get("departure_local")
    arrival_local = raw.get("arrival_local")

    # Traffic vs Static guardrail (Valhalla and un-timestamped routes are not live traffic)
    is_live_traffic = bool(raw.get("is_live_traffic", False))
    traffic_timestamp = raw.get("traffic_timestamp")
    if provider_id == "valhalla_osm_mcp" or not traffic_timestamp:
        is_live_traffic = False
        traffic_timestamp = None

    # Explicit Cost Basis & Fare Status
    raw_cost = raw.get("cost")
    cost_obj: TransportCost | None = None
    if isinstance(raw_cost, dict):
        amt_raw = raw_cost.get("amount")
        amt_dec: Decimal | None = None
        if amt_raw is not None:
            try:
                amt_dec = Decimal(str(amt_raw))
            except Exception:
                amt_dec = None

        cb_str = str(raw_cost.get("cost_basis") or "per_person").lower()
        try:
            cb_enum = CostBasis(cb_str)
        except ValueError:
            cb_enum = CostBasis.PER_PERSON

        fs_str = str(raw_cost.get("fare_status") or "estimated").lower()
        try:
            fs_enum = FareStatus(fs_str)
        except ValueError:
            fs_enum = FareStatus.ESTIMATED

        if amt_dec is None and fs_enum == FareStatus.QUOTED:
            fs_enum = FareStatus.UNAVAILABLE

        cost_obj = TransportCost(
            amount=amt_dec,
            currency=str(raw_cost.get("currency") or "USD"),
            cost_basis=cb_enum,
            fare_status=fs_enum,
        )

    # Transit Details
    transfers_count = raw.get("transfers_count")
    if transfers_count is not None:
        try:
            transfers_count = int(transfers_count)
        except (ValueError, TypeError):
            transfers_count = None

    walking_distance_meters = raw.get("walking_distance_meters")
    if walking_distance_meters is not None:
        try:
            walking_distance_meters = int(walking_distance_meters)
        except (ValueError, TypeError):
            walking_distance_meters = None

    service_alerts = raw.get("service_alerts")
    if not isinstance(service_alerts, list):
        service_alerts = []

    accessible = raw.get("accessible")
    if accessible is not None:
        accessible = bool(accessible)

    # Route Steps
    raw_steps = raw.get("route_steps") or []
    steps: list[RouteStep] = []
    if isinstance(raw_steps, list):
        for idx, st in enumerate(raw_steps, start=1):
            if isinstance(st, dict):
                st_mode_str = str(st.get("mode") or mode_str).lower()
                try:
                    st_mode_enum = TransportMode(st_mode_str)
                except ValueError:
                    st_mode_enum = TransportMode.PUBLIC_TRANSIT
                steps.append(
                    RouteStep(
                        step_index=st.get("step_index", idx),
                        mode=st_mode_enum,
                        instruction=str(st.get("instruction") or f"Step {idx}"),
                        distance_meters=st.get("distance_meters"),
                        duration_seconds=st.get("duration_seconds"),
                        departure_at=st.get("departure_at"),
                        arrival_at=st.get("arrival_at"),
                        line_name=st.get("line_name"),
                        agency_name=st.get("agency_name"),
                    )
                )

    confidence = float(raw.get("confidence", 1.0))

    return TransportRouteEntity(
        route_id=route_id,
        provider_id=provider_id,
        mode=mode_enum,
        origin=origin,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
        destination=destination,
        destination_lat=destination_lat,
        destination_lng=destination_lng,
        distance_meters=distance_meters,
        duration_seconds=duration_seconds,
        departure_at=departure_at,
        arrival_at=arrival_at,
        departure_local=departure_local,
        arrival_local=arrival_local,
        is_live_traffic=is_live_traffic,
        traffic_timestamp=traffic_timestamp,
        cost=cost_obj,
        transfers_count=transfers_count,
        walking_distance_meters=walking_distance_meters,
        service_alerts=service_alerts,
        accessible=accessible,
        route_steps=steps,
        confidence=confidence,
        guaranteed_travel_time=False,  # Constraint export flag
        provenance_refs=[f"{provider_id}:{route_id}"],
        raw_payload=raw,
    )


def deduplicate_transport_routes(
    routes: list[TransportRouteEntity],
) -> list[TransportRouteEntity]:
    """
    Conservative Deduplication for ground transport options (Step 20).
    Deduplicates identical mode/route options only when:
    1. Mode matches
    2. Origin coords/place match within <= 100m
    3. Destination coords/place match within <= 100m
    4. Departure times match within <= 300s (5 minutes)
    Distinct fare tiers (UberX vs UberXL vs Express Rail vs Local Bus) are kept separate.
    """
    if not routes:
        return []

    unique: list[TransportRouteEntity] = []

    for r in routes:
        duplicate = False
        for u in unique:
            # 1. Mode check
            if r.mode != u.mode:
                continue

            # Check for distinct service tiers / line names (e.g. UberX vs UberXL)
            r_tier = r.route_steps[0].line_name if r.route_steps else None
            u_tier = u.route_steps[0].line_name if u.route_steps else None
            if r_tier and u_tier and r_tier.lower() != u_tier.lower():
                continue

            # 2. Origin spatial match
            orig_match = False
            if (
                r.origin_lat is not None
                and r.origin_lng is not None
                and u.origin_lat is not None
                and u.origin_lng is not None
            ):
                dist_o = calculate_haversine_distance(
                    r.origin_lat, r.origin_lng, u.origin_lat, u.origin_lng
                )
                orig_match = dist_o <= 100.0
            else:
                orig_match = r.origin.lower().strip() == u.origin.lower().strip()

            if not orig_match:
                continue

            # 3. Destination spatial match
            dest_match = False
            if (
                r.destination_lat is not None
                and r.destination_lng is not None
                and u.destination_lat is not None
                and u.destination_lng is not None
            ):
                dist_d = calculate_haversine_distance(
                    r.destination_lat,
                    r.destination_lng,
                    u.destination_lat,
                    u.destination_lng,
                )
                dest_match = dist_d <= 100.0
            else:
                dest_match = (
                    r.destination.lower().strip() == u.destination.lower().strip()
                )

            if not dest_match:
                continue

            # 4. Departure time window (within 5 minutes)
            time_match = True
            if r.departure_at and u.departure_at:
                try:
                    dt1 = datetime.fromisoformat(r.departure_at.replace("Z", "+00:00"))
                    dt2 = datetime.fromisoformat(u.departure_at.replace("Z", "+00:00"))
                    delta = abs((dt1 - dt2).total_seconds())
                    time_match = delta <= 300.0
                except Exception:
                    time_match = r.departure_at == u.departure_at

            if orig_match and dest_match and time_match:
                duplicate = True
                # Merge provenance refs
                for p in r.provenance_refs:
                    if p not in u.provenance_refs:
                        u.provenance_refs.append(p)
                break

        if not duplicate:
            unique.append(r)

    return unique


def extract_scheduling_constraints(
    routes: list[TransportRouteEntity],
) -> list[TransportSchedulingConstraint]:
    """Exposes non-binding scheduling constraints for synthesis service (Step 20)."""
    constraints: list[TransportSchedulingConstraint] = []
    for r in routes:
        constraints.append(
            TransportSchedulingConstraint(
                route_id=r.route_id,
                mode=r.mode.value,
                duration_seconds=r.duration_seconds,
                distance_meters=r.distance_meters,
                guaranteed_travel_time=False,
            )
        )
    return constraints
