"""
Unit tests for Phase 5.3 Destination Research Agent (Step 15 & Step 16).
Validates normalized destination contracts, attraction deduplication, evidence-based tourist cautions,
source-authority levels, separate retrieval/publication dates, MCP adapters, and provider facade.
"""

import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from services.common.provider_models import (
    AttractionEntity,
    DestinationOverview,
    DestinationSearchRequest,
    Money,
    SourceAuthority,
)
from services.common.schemas import CloudEvent, PlanningInitiatedPayload
from services.destination_service import worker as dest_worker
from services.destination_service.adapters.tavily_mcp import TavilyMCPDestinationAdapter
from services.destination_service.normalizer import (
    calculate_haversine_distance,
    classify_source_authority,
    deduplicate_attractions,
    format_evidence_based_caution,
    parse_raw_destination_text,
)
from services.destination_service.provider import DestinationProvider


class TestDestinationExpansion(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 5.3 Destination Agent Expansion capabilities."""

    def test_destination_contract_models(self):
        """Verify typed destination domain contract models (Step 15)."""
        req = DestinationSearchRequest(
            destination="Kyoto", categories=["historical", "temple"]
        )
        self.assertEqual(req.destination, "Kyoto")
        self.assertTrue(req.include_events)

        overview = DestinationOverview(
            destination_id="dest_kyoto",
            place_name="Kyoto",
            country="Japan",
            geographic_context="Kansai region, Japan",
            latitude=35.0116,
            longitude=135.7681,
            overview_text="Historical capital of Japan known for temples and gardens.",
            best_time_to_visit="Spring & Autumn",
        )
        self.assertEqual(overview.place_name, "Kyoto")

        attr = AttractionEntity(
            attraction_id="attr_fushimi",
            name="Fushimi Inari Shrine",
            category="shrine",
            latitude=34.9671,
            longitude=135.7727,
            description="Famous shrine with thousands of vermilion torii gates.",
            est_visit_duration_hours=2.5,
            admission_fee=Money(amount=Decimal("0.00"), currency="JPY"),
            is_official=True,
            source_reference="official_tourism",
        )
        self.assertEqual(attr.name, "Fushimi Inari Shrine")
        self.assertTrue(attr.is_official)

    def test_classify_source_authority(self):
        """Verify source authority classification hierarchy (Step 16)."""
        gov_auth = classify_source_authority("government_official_portal.gov")
        self.assertEqual(gov_auth, SourceAuthority.OFFICIAL_GOVERNMENT)

        tour_auth = classify_source_authority("official_tourism_board")
        self.assertEqual(tour_auth, SourceAuthority.OFFICIAL_TOURISM)

        search_auth = classify_source_authority("tavily_mcp_search_snippet")
        self.assertEqual(search_auth, SourceAuthority.COMMUNITY_SEARCH)

    def test_haversine_and_attraction_deduplication(self):
        """Verify attraction deduplication via stable IDs, coordinates, and token overlap (Step 16)."""
        dist = calculate_haversine_distance(35.0116, 135.7681, 35.0130, 135.7690)
        self.assertLess(dist, 0.5)

        attr1 = AttractionEntity(
            attraction_id="attr_1",
            name="Kyoto Imperial Palace",
            category="historical",
            latitude=35.0254,
            longitude=135.7621,
            description="Official royal park and palace.",
            is_official=True,
        )

        # Duplicate nearby coordinate (<0.5km) & similar name
        attr2 = AttractionEntity(
            attraction_id="attr_2_community",
            name="Kyoto Imperial Palace Park",
            category="landmark",
            latitude=35.0258,
            longitude=135.7625,
            description="Community search listing for Imperial Palace.",
            is_official=False,
        )

        # Distinct attraction
        attr3 = AttractionEntity(
            attraction_id="attr_3",
            name="Kinkaku-ji Temple",
            category="temple",
            latitude=35.0394,
            longitude=135.7292,
            description="Golden Pavilion Temple.",
            is_official=True,
        )

        deduped = deduplicate_attractions([attr1, attr2, attr3])
        self.assertEqual(len(deduped), 2)
        # Verify official version preferred over search snippet
        names = [a.name for a in deduped]
        self.assertIn("Kyoto Imperial Palace", names)
        self.assertIn("Kinkaku-ji Temple", names)

    def test_tourist_caution_formatting(self):
        """Verify evidence-based tourist cautions are phrased objectively (Step 15)."""
        caution = format_evidence_based_caution(
            topic="Peak Season Transit Surcharges",
            raw_text="Transit operators in tourist hubs may apply peak season surcharges.",
            evidence="Travel advisory search snippet.",
            source_ref="official_guide",
        )
        self.assertEqual(caution.topic, "Peak Season Transit Surcharges")
        self.assertIn("Visitors should use caution", caution.caution_text)
        self.assertEqual(caution.source_reference, "official_guide")

    def test_separate_retrieval_and_effective_dates(self):
        """Verify retrieval timestamp is distinct from advisory effective/publication dates (Step 16)."""
        raw = "Safety Advisory for Tokyo: Exercise normal precautions."
        parsed = parse_raw_destination_text(raw, "Tokyo", provider_id="official_gov")

        self.assertIsNotNone(parsed.retrieved_at)
        self.assertGreater(len(parsed.safety_advisories), 0)
        adv = parsed.safety_advisories[0]
        self.assertIsNotNone(adv.publication_date)
        self.assertIsNotNone(adv.effective_date)
        self.assertNotEqual(parsed.retrieved_at, adv.publication_date)

    def test_parse_raw_destination_text_normalizer(self):
        """Verify text parser produces structured DestinationResearchResult (Step 15 & 16)."""
        text = (
            "Attractions in Paris:\n"
            "- Eiffel Tower - Iconic iron lattice tower on Champ de Mars.\n"
            "- Louvre Museum - World famous art gallery.\n"
            "Neighborhoods in Paris:\n"
            "- Le Marais - Historic district with trendy boutiques.\n"
        )
        res = parse_raw_destination_text(
            text, "Paris", provider_id="tavily_mcp", is_search_snippet=True
        )
        self.assertEqual(res.destination, "Paris")
        self.assertEqual(res.data_status, "degraded")
        self.assertTrue(res.is_estimate)
        self.assertGreaterEqual(len(res.attractions), 2)
        self.assertGreaterEqual(len(res.neighborhoods), 1)

    async def test_destination_mcp_adapters(self):
        """Verify Tavily and DuckDuckGo MCP destination adapters (Step 16)."""
        mock_provider = MagicMock()
        mock_provider.tavily_breaker = AsyncMock()
        mock_provider.tavily_breaker.call.return_value = (
            "Destination research for Barcelona: Sagrada Familia, Gothic Quarter."
        )

        tav_adapter = TavilyMCPDestinationAdapter(mock_provider)
        self.assertEqual(tav_adapter.domain, "destination")
        self.assertIn("destination.research", tav_adapter.get_capabilities())

        cred = await tav_adapter.validate_credentials()
        self.assertTrue(cred.is_valid)

        health = await tav_adapter.health_check()
        self.assertEqual(health.diagnostic_code, "OK")

        res = await tav_adapter.execute(destination="Barcelona")
        self.assertEqual(res.domain, "destination")
        self.assertIn("Barcelona", res.text)
        self.assertTrue(res.is_estimate)

    async def test_destination_provider_facade(self):
        """Verify DestinationProvider facade research execution with fallback (Step 15 & 16)."""
        provider = DestinationProvider()
        res = await provider.research_destination(
            destination="Rome", tenant_id="test_tenant"
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.domain, "destination")
        self.assertTrue(res.is_estimate)

    async def test_destination_worker_event_handler(self):
        """Verify Destination worker handle_planning_initiated processes CloudEvents (Step 15 & 16)."""
        payload = PlanningInitiatedPayload(
            correlation_id="trip_123",
            user_id="usr_test",
            tenant_id="default",
            user_query="Plan trip to Kyoto",
            destination="Kyoto",
        )
        event = CloudEvent[PlanningInitiatedPayload](
            source="test",
            type="travelbrain.planning.initiated",
            subject="trip_123",
            data=payload,
        )

        with (
            patch(
                "services.destination_service.worker.db_is_event_processed",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "services.destination_service.worker.db_is_workflow_cancelled",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "services.destination_service.worker.db_is_workflow_current",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "services.destination_service.worker.db_update_domain_attempt_state",
                new=AsyncMock(),
            ),
            patch(
                "services.destination_service.worker.db_mark_event_processed",
                new=AsyncMock(),
            ),
            patch(
                "services.destination_service.worker.event_bus.publish", new=AsyncMock()
            ) as mock_pub,
        ):
            await dest_worker.handle_planning_initiated(event)
            self.assertTrue(mock_pub.called)
            published_stream = mock_pub.call_args[0][0]
            self.assertEqual(published_stream, "stream:travel:destinations:completed")


if __name__ == "__main__":
    unittest.main()
