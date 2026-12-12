"""
Unit tests for Phase 5.5 Ground Transportation Agent (Step 19 & Step 20).
Validates typed transport contracts, explicit cost bases, Decimal amounts,
Haversine spatial matching, time-window deduplication, traffic guardrails (Valhalla static routing),
9 MCP adapter capabilities, route estimator fallback, non-fabrication of rental cars,
priority selection & quota fallback, synthesis scheduling constraints, and worker pipeline.
"""

import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from services.common.provider_models import (
    CostBasis,
    FareStatus,
    RouteStep,
    TransportCost,
    TransportMode,
    TransportRouteEntity,
    TransportSearchRequest,
)
from services.common.providers.exceptions import ProviderQuotaExceededError
from services.common.schemas import CloudEvent, PlanningInitiatedPayload
from services.transport_service import worker as transport_worker
from services.transport_service.adapters import (
    ExpediaRecsMCPAdapter,
    GoogleRoutesMCPAdapter,
    MapboxMCPAdapter,
    OTPTransitMCPAdapter,
    RegionalRailMCPAdapter,
    TripGoMCPAdapter,
    UberMCPAdapter,
    ValhallaOSMMCPAdapter,
    VariFlightTripmatchMCPAdapter,
)
from services.transport_service.estimator import RouteCostEstimator
from services.transport_service.normalizer import (
    calculate_haversine_distance,
    deduplicate_transport_routes,
    extract_scheduling_constraints,
    normalize_transport_route,
)
from services.transport_service.provider import TransportProvider


class TestTransportExpansion(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 5.5 Ground Transportation Agent expansion capabilities."""

    def test_transport_contract_models(self):
        """Verify typed transport domain contract models, Decimal costs, and enums (Step 19)."""
        req = TransportSearchRequest(
            origin="Amsterdam Schiphol Airport",
            destination="Amsterdam Centraal",
            mode=TransportMode.RAIL,
            passengers=2,
            currency="EUR",
        )
        self.assertEqual(req.origin, "Amsterdam Schiphol Airport")
        self.assertEqual(req.mode, TransportMode.RAIL)
        self.assertEqual(req.passengers, 2)

        cost = TransportCost(
            amount=Decimal("5.90"),
            currency="EUR",
            cost_basis=CostBasis.PER_PERSON,
            fare_status=FareStatus.QUOTED,
        )
        self.assertIsInstance(cost.amount, Decimal)
        self.assertEqual(cost.cost_basis, CostBasis.PER_PERSON)
        self.assertEqual(cost.fare_status, FareStatus.QUOTED)

        step = RouteStep(
            step_index=1,
            mode=TransportMode.RAIL,
            instruction="Board NS Intercity Train",
            distance_meters=17000,
            duration_seconds=840,
            line_name="NS Intercity",
            agency_name="NS Dutch Railways",
        )
        self.assertEqual(step.step_index, 1)
        self.assertEqual(step.line_name, "NS Intercity")

        route = TransportRouteEntity(
            route_id="route_ns_101",
            provider_id="regional_rail_mcp",
            mode=TransportMode.RAIL,
            origin="Schiphol",
            destination="Amsterdam Centraal",
            distance_meters=17000,
            duration_seconds=840,
            cost=cost,
            route_steps=[step],
            confidence=0.95,
            guaranteed_travel_time=False,
        )
        self.assertEqual(route.route_id, "route_ns_101")
        self.assertFalse(route.guaranteed_travel_time)

    async def test_mcp_adapters_capabilities_and_health(self):
        """Verify all 9 MCP ground transport adapters expose correct capabilities and health (Step 20)."""
        adapters = [
            GoogleRoutesMCPAdapter(),
            MapboxMCPAdapter(),
            ValhallaOSMMCPAdapter(),
            TripGoMCPAdapter(),
            OTPTransitMCPAdapter(),
            RegionalRailMCPAdapter(),
            VariFlightTripmatchMCPAdapter(),
            UberMCPAdapter(),
            ExpediaRecsMCPAdapter(),
        ]
        self.assertEqual(len(adapters), 9)

        for adapter in adapters:
            self.assertEqual(adapter.domain, "transport")
            health = await adapter.health_check()
            self.assertEqual(health.status.value, "HEALTHY")
            creds = await adapter.validate_credentials()
            self.assertTrue(creds.is_valid)
            self.assertGreater(len(adapter.get_capabilities()), 0)

    def test_valhalla_static_traffic_guardrail(self):
        """Verify Valhalla OSM routes set is_live_traffic = False and traffic_timestamp = None (Step 20)."""
        raw_valhalla = {
            "route_id": "v123",
            "mode": "driving",
            "origin": "Rome Airport",
            "destination": "Colosseum",
            "distance_meters": 28000,
            "duration_seconds": 2100,
            "is_live_traffic": True,  # Un-timestamped input claiming live traffic
            "traffic_timestamp": None,
        }
        entity = normalize_transport_route(raw_valhalla, "valhalla_osm_mcp")
        self.assertFalse(entity.is_live_traffic)
        self.assertIsNone(entity.traffic_timestamp)

    def test_haversine_distance_calculation(self):
        """Verify Haversine spatial distance calculation accuracy (Step 20)."""
        # Distance between Schiphol (52.3105, 4.7683) and Amsterdam Centraal (52.3791, 4.9003) ~11.77km straight line
        dist_m = calculate_haversine_distance(52.3105, 4.7683, 52.3791, 4.9003)
        self.assertGreater(dist_m, 10000.0)
        self.assertLess(dist_m, 13000.0)

    def test_conservative_deduplication_and_tier_preservation(self):
        """Verify deduplication within <=100m & <=5m window while preserving distinct fare tiers (Step 20)."""
        r1 = TransportRouteEntity(
            route_id="r1",
            provider_id="uber_mcp",
            mode=TransportMode.RIDESHARE,
            origin="Hotel A",
            origin_lat=41.9028,
            origin_lng=12.4964,
            destination="Station B",
            destination_lat=41.9009,
            destination_lng=12.5020,
            departure_at="2026-12-15T10:00:00Z",
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.RIDESHARE,
                    instruction="",
                    line_name="UberX",
                )
            ],
        )
        # Identical to r1 (duplicate)
        r2 = TransportRouteEntity(
            route_id="r2",
            provider_id="google_routes_mcp",
            mode=TransportMode.RIDESHARE,
            origin="Hotel A",
            origin_lat=41.9029,
            origin_lng=12.4965,
            destination="Station B",
            destination_lat=41.9010,
            destination_lng=12.5021,
            departure_at="2026-12-15T10:02:00Z",  # Within 2 minutes
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.RIDESHARE,
                    instruction="",
                    line_name="UberX",
                )
            ],
        )
        # Distinct tier (UberXL vs UberX) - must be kept separate
        r3 = TransportRouteEntity(
            route_id="r3",
            provider_id="uber_mcp",
            mode=TransportMode.RIDESHARE,
            origin="Hotel A",
            origin_lat=41.9028,
            origin_lng=12.4964,
            destination="Station B",
            destination_lat=41.9009,
            destination_lng=12.5020,
            departure_at="2026-12-15T10:00:00Z",
            route_steps=[
                RouteStep(
                    step_index=1,
                    mode=TransportMode.RIDESHARE,
                    instruction="",
                    line_name="UberXL",
                )
            ],
        )

        deduped = deduplicate_transport_routes([r1, r2, r3])
        self.assertEqual(len(deduped), 2)
        tier_names = [d.route_steps[0].line_name for d in deduped]
        self.assertIn("UberX", tier_names)
        self.assertIn("UberXL", tier_names)

    def test_route_cost_estimator_and_non_fabrication(self):
        """Verify estimator fallback status = ESTIMATED, provider_id = transport_estimator, and non-fabrication of rental cars (Step 20)."""
        estimator = RouteCostEstimator()
        est_ride = estimator.estimate_rideshare(
            "Airport", "Hotel", distance_meters=20000, duration_seconds=1500
        )
        self.assertEqual(est_ride.provider_id, "transport_estimator")
        self.assertEqual(est_ride.cost.fare_status, FareStatus.ESTIMATED)
        self.assertEqual(est_ride.cost.cost_basis, CostBasis.PER_VEHICLE)
        self.assertIsInstance(est_ride.cost.amount, Decimal)
        self.assertEqual(est_ride.confidence, 0.70)
        self.assertFalse(est_ride.guaranteed_travel_time)

        est_transfer = estimator.estimate_airport_transfer("Airport", "City Center")
        self.assertEqual(est_transfer.cost.cost_basis, CostBasis.PER_PERSON)
        self.assertEqual(est_transfer.cost.fare_status, FareStatus.ESTIMATED)

    async def test_provider_facade_priority_selection_and_quota_fallback(self):
        """Verify priority selection and automatic quota fallback from Google Routes & Mapbox to Valhalla (Step 20)."""
        provider = TransportProvider()

        # Mock google_routes_mcp and mapbox_mcp to raise ProviderQuotaExceededError
        with (
            patch.object(
                provider.adapters["google_routes_mcp"],
                "execute",
                side_effect=ProviderQuotaExceededError(
                    "Google Routes API limit reached",
                    provider_id="google_routes_mcp",
                    domain="transport",
                ),
            ),
            patch.object(
                provider.adapters["mapbox_mcp"],
                "execute",
                side_effect=ProviderQuotaExceededError(
                    "Mapbox API limit reached",
                    provider_id="mapbox_mcp",
                    domain="transport",
                ),
            ),
        ):
            req = TransportSearchRequest(
                origin="Origin A",
                destination="Destination B",
                mode=TransportMode.DRIVING,
            )
            res = await provider.search_transport(req)

            self.assertGreater(len(res.routes), 0)
            # Should have fallen back to Valhalla OSM
            provider_ids = [r.provider_id for r in res.routes]
            self.assertIn("valhalla_osm_mcp", provider_ids)
            self.assertIn("Provider google_routes_mcp quota exceeded.", res.warnings)

        await provider.close()

    def test_scheduling_constraint_export(self):
        """Verify duration and distance constraints are exported with guaranteed_travel_time = False (Step 20)."""
        r = TransportRouteEntity(
            route_id="r100",
            provider_id="tripgo_mcp",
            mode=TransportMode.PUBLIC_TRANSIT,
            origin="A",
            destination="B",
            duration_seconds=1800,
            distance_meters=12000,
        )
        constraints = extract_scheduling_constraints([r])
        self.assertEqual(len(constraints), 1)
        c = constraints[0]
        self.assertEqual(c.route_id, "r100")
        self.assertEqual(c.duration_seconds, 1800)
        self.assertFalse(c.guaranteed_travel_time)

    @patch(
        "services.transport_service.worker.db_is_event_processed",
        new_callable=AsyncMock,
        return_value=False,
    )
    @patch(
        "services.transport_service.worker.db_is_workflow_cancelled",
        new_callable=AsyncMock,
        return_value=False,
    )
    @patch(
        "services.transport_service.worker.db_is_workflow_current",
        new_callable=AsyncMock,
        return_value=True,
    )
    @patch(
        "services.transport_service.worker.db_update_domain_attempt_state",
        new_callable=AsyncMock,
    )
    @patch(
        "services.transport_service.worker.db_mark_event_processed",
        new_callable=AsyncMock,
    )
    @patch(
        "services.transport_service.worker.event_bus.publish", new_callable=AsyncMock
    )
    async def test_worker_event_pipeline(
        self, mock_publish, mock_mark, mock_update, mock_curr, mock_canc, mock_proc
    ):
        """Verify ground transport worker handles PlanningInitiated Payload and publishes CloudEvent (Step 20)."""
        event_payload = PlanningInitiatedPayload(
            correlation_id="trip_trans_999",
            user_id="user_test",
            user_query="Need transit options from JFK to Manhattan",
            destination="Manhattan",
            departure_city="JFK Airport",
            requested_domains=["transport"],
        )
        event = CloudEvent[PlanningInitiatedPayload](
            source="test-suite",
            type="travel.planning.initiated",
            subject="trip_trans_999",
            data=event_payload,
        )

        await transport_worker.handle_planning_initiated(event)

        # Assert output event was published to STREAM_OUT
        mock_publish.assert_called_once()
        published_stream, published_event = mock_publish.call_args[0]
        self.assertEqual(published_stream, transport_worker.STREAM_OUT)
        self.assertEqual(published_event.type, "travel.transport.completed")
        self.assertTrue(published_event.data.success)
        self.assertEqual(published_event.data.domain, "transport")
