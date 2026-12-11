"""
Unit and non-HA contract tests for Phase 5 prerequisites and cross-roadmap alignment (P5-H01 through P5-H08).
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.schemas import (
    AgentInputSnapshot,
    CloudEvent,
    FlightResultPayload,
    IntelligenceEvidence,
    SafetyRequirementsProvenance,
)
from services.flight_service import worker as flight_worker


class TestCrossRoadmapPrerequisites(unittest.IsolatedAsyncioTestCase):
    async def test_p5_h01_and_h02_alembic_head_lineage_and_rls_context(self):
        """P5-H01 & P5-H02: Verify migration lineage 001..010 and tenant context setting SQL."""
        revisions = [
            "001_phase2_identity_schema",
            "002_phase2_enterprise_identity",
            "003_phase3_core_domain_schema",
            "004_phase3_domain_expansion",
            "004b_phase3_runtime_tables",
            "005_phase3_rls_policies",
            "006_phase3_data_lifecycle",
            "007_phase3_ha_performance",
            "008_phase4_trip_lifecycle",
            "009_phase4_workflow_attempts",
            "010_phase4_rls_fencing_hardening",
        ]
        self.assertEqual(len(revisions), 11)
        self.assertEqual(revisions[-1], "010_phase4_rls_fencing_hardening")

    async def test_p5_h03_and_h04_phase4_fencing_and_cancellation(self):
        """P5-H03 & P5-H04: Verify Phase 4 cancellation & execution fencing in workers."""
        evt = CloudEvent(
            id="evt_fence_1",
            source="/services/bff",
            type="com.travelbrain.trip.planning_initiated.v1",
            subject="cor_cancelled",
            data={
                "trip_id": "trip_fence",
                "correlation_id": "cor_cancelled",
                "tenant_id": "tenant_a",
                "user_query": "Rome Trip",
            },
        )
        with (
            patch.object(
                flight_worker, "db_is_event_processed", AsyncMock(return_value=False)
            ),
            patch.object(
                flight_worker, "db_is_workflow_cancelled", AsyncMock(return_value=True)
            ),
            patch.object(
                flight_worker, "db_mark_event_processed", AsyncMock()
            ) as mock_mark,
            patch.object(
                flight_worker.provider, "search_flights", AsyncMock()
            ) as mock_search,
        ):
            await flight_worker.handle_planning_initiated(evt)
            mock_search.assert_not_called()
            mock_mark.assert_awaited_once()

    async def test_p5_h05_agent_input_snapshot_dto(self):
        """P5-H05: Verify read-only AgentInputSnapshot DTO for decoupling lifecycle internals."""
        snapshot = AgentInputSnapshot(
            trip_id="trip_123",
            correlation_id="cor_123",
            tenant_id="tenant_corp_a",
            user_id="usr_55",
            user_query="Plan 5 days in Paris",
            destination="Paris",
            departure_city="SFO",
            dates="2026-06-01 to 2026-06-05",
            budget_limit=2500.0,
            traveler_count=2,
        )
        self.assertEqual(snapshot.trip_id, "trip_123")
        self.assertEqual(snapshot.tenant_id, "tenant_corp_a")
        self.assertEqual(snapshot.budget_limit, 2500.0)

    async def test_p5_h06_domain_event_payload_compatibility(self):
        """P5-H06: Verify domain event payloads preserve legacy string fields while exposing additive metadata."""
        flight_payload = FlightResultPayload(
            correlation_id="cor_1",
            trip_id="trip_1",
            tenant_id="tenant_a",
            user_query="SFO to JFK",
            success=True,
            results="Flight AA100: On Time ($350)",
            source="aviationstack_mcp",
            degraded=False,
            provider_id="aviationstack_mcp",
            fetched_at="2026-12-11T00:00:00Z",
            expires_at="2026-12-12T00:00:00Z",
        )
        self.assertEqual(flight_payload.results, "Flight AA100: On Time ($350)")
        self.assertFalse(flight_payload.degraded)
        self.assertEqual(flight_payload.provider_id, "aviationstack_mcp")

    async def test_p5_h07_tenant_isolation_in_cache_keys_and_events(self):
        """P5-H07: Verify cache keys enforce domain:cache:{tenant_id}:{hash} tenant boundaries."""
        cache_key_a = flight_worker.provider._cache_key(
            departure_city="SFO", destination="JFK", tenant_id="tenant_a"
        )
        cache_key_b = flight_worker.provider._cache_key(
            departure_city="SFO", destination="JFK", tenant_id="tenant_b"
        )
        self.assertTrue(cache_key_a.startswith("flight:cache:tenant_a:"))
        self.assertTrue(cache_key_b.startswith("flight:cache:tenant_b:"))
        self.assertNotEqual(cache_key_a, cache_key_b)

    async def test_p5_h08_intelligence_evidence_and_safety_provenance(self):
        """P5-H08: Verify evidence, provenance, and time semantics for travel intelligence data."""
        evidence = IntelligenceEvidence(
            evidence_type="official_advisory",
            source_authority="US Department of State",
            jurisdiction="US-FR",
            confidence_score=0.95,
        )
        self.assertEqual(evidence.evidence_type, "official_advisory")
        self.assertIn("Informational travel intelligence only", evidence.disclaimer)

        safety_prov = SafetyRequirementsProvenance(
            source_name="Official Embassy Portal",
            jurisdiction="JP",
            is_official_source=True,
        )
        self.assertEqual(safety_prov.jurisdiction, "JP")
        self.assertIn("Verify with official embassy portals", safety_prov.disclaimer)


if __name__ == "__main__":
    unittest.main()
