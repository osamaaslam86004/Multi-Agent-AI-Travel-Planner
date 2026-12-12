"""
Unit tests for Phase 5.4 Activities & Attractions Agent (Step 17 & Step 18).
Validates normalized activity contracts, evidence-based classifications, Decimal prices,
booking link validation, Haversine title-similarity deduplication, scheduling constraints,
rain alternatives, live availability fencing, provider facade, and worker event pipeline.
"""

import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from services.activities_service import worker as act_worker
from services.activities_service.contracts import (
    ActivitySearchPayload,
)
from services.activities_service.normalizer import (
    calculate_haversine_distance,
    deduplicate_activities,
    extract_scheduling_constraints,
    normalize_activity_entity,
    validate_booking_url,
)
from services.activities_service.provider import ActivitiesProvider
from services.activities_service.ranking import (
    match_rain_alternatives,
    rank_activities,
)
from services.common.provider_models import (
    ActivityEntity,
    ActivityOpeningHours,
    ActivitySearchRequest,
    ActivityTicketPrice,
    IndoorOutdoorClassification,
    ReservationRequirement,
)
from services.common.schemas import CloudEvent, PlanningInitiatedPayload


class TestActivitiesExpansion(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 5.4 Activities Agent Expansion capabilities."""

    def test_activity_contract_models(self):
        """Verify typed activity domain contract models and Decimal prices (Step 17)."""
        req = ActivitySearchRequest(
            destination="Rome", category="museum", max_price=Decimal("50.00")
        )
        self.assertEqual(req.destination, "Rome")
        self.assertEqual(req.category, "museum")

        opening = ActivityOpeningHours(
            day_of_week=1,
            open_time="09:00",
            close_time="17:00",
            closure_notes="Closed on Mondays",
        )
        self.assertEqual(opening.open_time, "09:00")

        price = ActivityTicketPrice(
            amount=Decimal("25.50"),
            currency="EUR",
            age_group="adult",
            ticket_type="skip_the_line",
        )
        self.assertIsInstance(price.amount, Decimal)
        self.assertEqual(price.currency, "EUR")

        act = ActivityEntity(
            activity_id="act_viator_101",
            provider_id="viator_experiences_mcp",
            title="Colosseum Guided Tour",
            category="tour",
            duration_minutes=180,
            opening_hours=[opening],
            ticket_prices=[price],
            reservation_status=ReservationRequirement.RESERVATION_REQUIRED,
            booking_url="https://example.com/viator/colosseum",
            family_suitable=True,
            accessible=True,
            indoor_outdoor=IndoorOutdoorClassification.OUTDOOR,
        )
        self.assertEqual(act.title, "Colosseum Guided Tour")
        self.assertEqual(
            act.reservation_status, ReservationRequirement.RESERVATION_REQUIRED
        )
        self.assertTrue(act.family_suitable)

    def test_activity_normalization_and_strict_evidence(self):
        """Verify normalization, Decimal pricing, safe booking URLs, and evidence-only fields (Step 18)."""
        raw_data = {
            "external_id": "ext_999",
            "title": " Vatican Museums & Sistine Chapel ",
            "category": "Museum",
            "duration": "2.5",  # 2.5 hours -> 150 minutes
            "ticket_prices": [
                {"amount": "30.00", "currency": "EUR", "age_group": "adult"}
            ],
            "opening_hours": [
                {"day_of_week": 2, "open_time": "08:30", "close_time": "18:00"}
            ],
            "booking_url": "https://example.com/vatican/tickets",
            "reservation_status": "reservation_required",
            "wheelchair": "yes",
            # family_suitable left out -> must default to None
        }
        act = normalize_activity_entity(raw_data, "google_places_new_mcp")
        self.assertEqual(act.title, "Vatican Museums & Sistine Chapel")
        self.assertEqual(act.duration_minutes, 150)
        self.assertEqual(len(act.ticket_prices), 1)
        self.assertIsInstance(act.ticket_prices[0].amount, Decimal)
        self.assertEqual(act.ticket_prices[0].amount, Decimal("30.00"))
        self.assertEqual(
            act.reservation_status, ReservationRequirement.RESERVATION_REQUIRED
        )
        self.assertTrue(act.accessible)
        self.assertIsNone(act.family_suitable)  # Evidence-only strictness
        self.assertEqual(act.booking_url, "https://example.com/vatican/tickets")

        # Test booking URL safety (never synthesize non-https URLs)
        self.assertIsNone(validate_booking_url("ftp://example.com/item"))
        self.assertIsNone(validate_booking_url("not_a_url"))
        self.assertEqual(
            validate_booking_url("https://example.com/book"),
            "https://example.com/book",
        )

    def test_haversine_and_activity_deduplication(self):
        """Verify Haversine distance and conservative title-similarity deduplication (Step 18)."""
        dist = calculate_haversine_distance(41.8902, 12.4922, 41.8910, 12.4930)
        self.assertLess(dist, 0.15)  # Under 150 meters

        act1 = ActivityEntity(
            activity_id="act_1",
            provider_id="viator_experiences_mcp",
            external_id="viator_colosseum",
            title="Rome Colosseum Express Guided Walking Tour",
            latitude=41.8902,
            longitude=12.4922,
            duration_minutes=120,
            booking_url="https://example.com/viator/colosseum",
            provenance_refs=["viator:colosseum"],
        )
        act2 = ActivityEntity(
            activity_id="act_2",
            provider_id="google_places_new_mcp",
            place_id="place_colosseum",
            title="Rome Colosseum Express Guided Tour",
            latitude=41.8905,
            longitude=12.4925,
            duration_minutes=120,
            provenance_refs=["google:colosseum"],
        )
        act3 = ActivityEntity(
            activity_id="act_3",
            provider_id="osm_overpass_mcp",
            title="Borghese Gallery & Museum",
            latitude=41.9142,
            longitude=12.4921,
            duration_minutes=150,
            indoor_outdoor=IndoorOutdoorClassification.INDOOR,
            provenance_refs=["osm:borghese"],
        )

        deduped = deduplicate_activities([act1, act2, act3])
        self.assertEqual(len(deduped), 2)
        titles = [a.title for a in deduped]
        self.assertIn("Rome Colosseum Express Guided Walking Tour", titles)
        self.assertIn("Borghese Gallery & Museum", titles)

        colosseum_merged = next(a for a in deduped if "Colosseum" in a.title)
        self.assertEqual(len(colosseum_merged.provenance_refs), 2)

    def test_extract_scheduling_constraints(self):
        """Verify extraction of typed scheduling constraints for synthesis_service (Step 18)."""
        act = ActivityEntity(
            activity_id="act_101",
            provider_id="viator_experiences_mcp",
            title="Uffizi Gallery Tour",
            duration_minutes=180,
            opening_hours=[
                ActivityOpeningHours(
                    day_of_week=2, open_time="08:15", close_time="18:50"
                )
            ],
            reservation_status=ReservationRequirement.RESERVATION_REQUIRED,
            indoor_outdoor=IndoorOutdoorClassification.INDOOR,
        )
        constraints = extract_scheduling_constraints([act])
        self.assertEqual(len(constraints), 1)
        c = constraints[0]
        self.assertEqual(c.activity_id, "act_101")
        self.assertEqual(c.duration_minutes, 180)
        self.assertEqual(
            c.reservation_status, ReservationRequirement.RESERVATION_REQUIRED
        )
        self.assertEqual(c.indoor_outdoor, IndoorOutdoorClassification.INDOOR)
        self.assertEqual(len(c.opening_intervals), 1)

    def test_ranking_and_rain_alternatives(self):
        """Verify activity ranking and rain alternative selection (Step 17 & 18)."""
        act_indoor = ActivityEntity(
            activity_id="act_museum",
            provider_id="osm_overpass_mcp",
            title="Capitoline Museums",
            category="museum",
            indoor_outdoor=IndoorOutdoorClassification.INDOOR,
            rating=4.7,
            review_count=5000,
        )
        act_outdoor = ActivityEntity(
            activity_id="act_park",
            provider_id="osm_overpass_mcp",
            title="Villa Borghese Park Stroll",
            category="park",
            indoor_outdoor=IndoorOutdoorClassification.OUTDOOR,
            rating=4.6,
            review_count=3000,
        )
        ranked = rank_activities([act_outdoor, act_indoor])
        self.assertEqual(ranked[0].activity_id, "act_museum")  # Highest score first

        alts, flags = match_rain_alternatives([act_outdoor, act_indoor])
        self.assertEqual(len(alts), 1)
        self.assertEqual(alts[0].activity_id, "act_museum")
        self.assertEqual(flags, [])

        act_unknown = ActivityEntity(
            activity_id="act_unknown",
            provider_id="web_research_fallback_mcp",
            title="Unclassified Mystery Tour",
            indoor_outdoor=IndoorOutdoorClassification.UNKNOWN,
        )
        alts_unverified, flags_unverified = match_rain_alternatives([act_unknown])
        self.assertIn("RAIN_ALTERNATIVE_UNVERIFIED", flags_unverified)

    async def test_availability_check_policy(self):
        """Verify availability check fencing (Live inventory tier only, no POI/UGC fallback) (Step 18)."""
        provider = ActivitiesProvider()
        with (
            patch.object(
                provider.adapters["viator_experiences_mcp"],
                "execute",
                side_effect=Exception("Viator API down"),
            ),
            patch.object(
                provider.adapters["peek_mcp"],
                "execute",
                side_effect=Exception("Peek API down"),
            ),
            patch.object(
                provider.adapters["ticketmaster_mcp"],
                "execute",
                side_effect=Exception("Ticketmaster API down"),
            ),
        ):
            res = await provider.check_availability("act_999", "Rome")
            self.assertTrue(res.degraded)
            self.assertEqual(res.source, "live_inventory_unavailable")

    async def test_activities_provider_facade(self):
        """Verify ActivitiesProvider facade 4-tier search execution and payload (Step 17 & 18)."""
        provider = ActivitiesProvider()
        payload = await provider.search_activities("Rome", category="tour")
        self.assertIsInstance(payload, ActivitySearchPayload)
        self.assertEqual(payload.destination, "Rome")
        self.assertGreater(len(payload.activities), 0)
        self.assertGreater(len(payload.scheduling_constraints), 0)

    async def test_activities_worker(self):
        """Verify background worker handles PlanningInitiated event and publishes ActivityResult (Step 17)."""
        event = CloudEvent[PlanningInitiatedPayload](
            source="test-orchestrator",
            type="travel.planning.initiated",
            subject="trip_act_123",
            data=PlanningInitiatedPayload(
                correlation_id="trip_act_123",
                user_id="user_456",
                tenant_id="default",
                user_query="Planning 3-day trip to Rome",
                destination="Rome",
            ),
        )

        with (
            patch.object(act_worker, "db_is_event_processed", return_value=False),
            patch.object(act_worker, "db_is_workflow_cancelled", return_value=False),
            patch.object(act_worker, "db_is_workflow_current", return_value=True),
            patch.object(act_worker, "db_update_domain_attempt_state", new=AsyncMock()),
            patch.object(act_worker, "db_mark_event_processed", new=AsyncMock()),
            patch.object(
                act_worker.event_bus, "publish", new=AsyncMock()
            ) as mock_publish,
        ):
            await act_worker.handle_planning_initiated(event)
            mock_publish.assert_called_once()
            call_args = mock_publish.call_args
            stream_out = call_args[0][0]
            cloud_evt = call_args[0][1]
            self.assertEqual(stream_out, "stream:travel:activities:completed")
            self.assertEqual(cloud_evt.data.correlation_id, "trip_act_123")
            self.assertTrue(cloud_evt.data.success)


if __name__ == "__main__":
    unittest.main()
