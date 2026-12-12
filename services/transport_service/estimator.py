"""
Route & Cost Estimator Fallback Module (Step 20 & Phase 5.5).
Calculates fallback ground transportation duration and fare estimates when live taxi,
rideshare, or transit APIs are unavailable. All outputs carry provider_id = "transport_estimator",
status = ESTIMATED, explicit cost basis, confidence labels, and guaranteed_travel_time = False.
Never fabricates rental car pricing or options.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal

from services.common.provider_models import (
    CostBasis,
    FareStatus,
    RouteStep,
    TransportCost,
    TransportMode,
    TransportRouteEntity,
)

logger = logging.getLogger("travelbrain.transport_estimator")


class RouteCostEstimator:
    """Estimates routing, duration, and fare baselines when live provider APIs fail or lack pricing."""

    def __init__(
        self,
        base_taxi_flagfall: Decimal = Decimal("3.50"),
        per_km_rate: Decimal = Decimal("1.80"),
        per_min_rate: Decimal = Decimal("0.35"),
    ):
        self.base_taxi_flagfall = base_taxi_flagfall
        self.per_km_rate = per_km_rate
        self.per_min_rate = per_min_rate

    def estimate_rideshare(
        self,
        origin: str,
        destination: str,
        distance_meters: int | None = None,
        duration_seconds: int | None = None,
        currency: str = "USD",
    ) -> TransportRouteEntity:
        """Estimates taxi / ride-share fare based on distance and duration (Step 20)."""
        dist_m = distance_meters if distance_meters is not None else 15000
        dur_s = duration_seconds if duration_seconds is not None else 1200

        dist_km = Decimal(str(dist_m)) / Decimal("1000.0")
        dur_min = Decimal(str(dur_s)) / Decimal("60.0")

        est_fare = (
            self.base_taxi_flagfall
            + (dist_km * self.per_km_rate)
            + (dur_min * self.per_min_rate)
        ).quantize(Decimal("0.01"))

        now_utc = datetime.now(UTC).isoformat()

        return TransportRouteEntity(
            route_id=f"est_rideshare_{hash(f'{origin}_{destination}') & 0xFFFFFFFF}",
            provider_id="transport_estimator",
            mode=TransportMode.RIDESHARE,
            origin=origin,
            destination=destination,
            distance_meters=dist_m,
            duration_seconds=dur_s,
            is_live_traffic=False,
            traffic_timestamp=None,
            cost=TransportCost(
                amount=est_fare,
                currency=currency,
                cost_basis=CostBasis.PER_VEHICLE,
                fare_status=FareStatus.ESTIMATED,
            ),
            transfers_count=0,
            walking_distance_meters=100,
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.RIDESHARE,
                    instruction=f"Estimated taxi / rideshare from {origin} to {destination}",
                    distance_meters=dist_m,
                    duration_seconds=dur_s,
                )
            ],
            confidence=0.70,
            guaranteed_travel_time=False,
            provenance_refs=[f"transport_estimator:{now_utc}"],
        )

    def estimate_airport_transfer(
        self,
        origin: str,
        destination: str,
        distance_meters: int | None = None,
        duration_seconds: int | None = None,
        currency: str = "USD",
    ) -> TransportRouteEntity:
        """Estimates airport transfer fare (rail express or express shuttle baseline)."""
        dist_m = distance_meters if distance_meters is not None else 25000
        dur_s = duration_seconds if duration_seconds is not None else 1800

        # Typical express rail / airport shuttle flat rate baseline
        dist_km = Decimal(str(dist_m)) / Decimal("1000.0")
        est_fare = (Decimal("10.00") + (dist_km * Decimal("0.30"))).quantize(
            Decimal("0.01")
        )

        now_utc = datetime.now(UTC).isoformat()

        return TransportRouteEntity(
            route_id=f"est_transfer_{hash(f'{origin}_{destination}') & 0xFFFFFFFF}",
            provider_id="transport_estimator",
            mode=TransportMode.AIRPORT_TRANSFER,
            origin=origin,
            destination=destination,
            distance_meters=dist_m,
            duration_seconds=dur_s,
            is_live_traffic=False,
            traffic_timestamp=None,
            cost=TransportCost(
                amount=est_fare,
                currency=currency,
                cost_basis=CostBasis.PER_PERSON,
                fare_status=FareStatus.ESTIMATED,
            ),
            transfers_count=0,
            walking_distance_meters=200,
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.AIRPORT_TRANSFER,
                    instruction=f"Estimated airport shuttle / express transfer from {origin} to {destination}",
                    distance_meters=dist_m,
                    duration_seconds=dur_s,
                )
            ],
            confidence=0.75,
            guaranteed_travel_time=False,
            provenance_refs=[f"transport_estimator:{now_utc}"],
        )

    def estimate_public_transit(
        self,
        origin: str,
        destination: str,
        distance_meters: int | None = None,
        duration_seconds: int | None = None,
        currency: str = "USD",
    ) -> TransportRouteEntity:
        """Estimates public transit fare baseline."""
        dist_m = distance_meters if distance_meters is not None else 10000
        dur_s = duration_seconds if duration_seconds is not None else 1500

        # Flat metro / bus ticket estimate baseline
        est_fare = Decimal("3.20")
        now_utc = datetime.now(UTC).isoformat()

        return TransportRouteEntity(
            route_id=f"est_transit_{hash(f'{origin}_{destination}') & 0xFFFFFFFF}",
            provider_id="transport_estimator",
            mode=TransportMode.PUBLIC_TRANSIT,
            origin=origin,
            destination=destination,
            distance_meters=dist_m,
            duration_seconds=dur_s,
            is_live_traffic=False,
            traffic_timestamp=None,
            cost=TransportCost(
                amount=est_fare,
                currency=currency,
                cost_basis=CostBasis.PER_PERSON,
                fare_status=FareStatus.ESTIMATED,
            ),
            transfers_count=1,
            walking_distance_meters=350,
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.PUBLIC_TRANSIT,
                    instruction=f"Estimated public transit connection from {origin} to {destination}",
                    distance_meters=dist_m,
                    duration_seconds=dur_s,
                )
            ],
            confidence=0.65,
            guaranteed_travel_time=False,
            provenance_refs=[f"transport_estimator:{now_utc}"],
        )


global_route_estimator = RouteCostEstimator()
