"""
Unit tests for Phase 5 Event Schemas, Version Compatibility, and CloudEvents (Section 13.3 - test_phase5_events.py).
"""

import unittest

from services.contracts.events import (
    DOMAIN_STREAM_MAP,
    CloudEvent,
    PlanningInitiatedPayload,
)


class TestPhase5Events(unittest.TestCase):
    def test_planning_initiated_payload_serialization(self):
        payload = PlanningInitiatedPayload(
            trip_id="trip_event_100",
            tenant_id="tenant_alpha",
            destination="Tokyo, Japan",
            origin="LAX",
            requested_domains=[
                "flight",
                "hotel",
                "weather",
                "destination",
                "activities",
                "transport",
                "requirements",
            ],
        )
        data = payload.model_dump()
        self.assertEqual(data["trip_id"], "trip_event_100")
        self.assertEqual(len(data["requested_domains"]), 7)

        # Roundtrip parse
        parsed = PlanningInitiatedPayload.model_validate(data)
        self.assertEqual(parsed.destination, "Tokyo, Japan")

    def test_cloudevent_structure(self):
        ce = CloudEvent(
            id="evt_12345",
            source="/services/bff_gateway",
            type="com.travelbrain.trip.planning.initiated",
            tenant_id="tenant_alpha",
            data={"trip_id": "trip_ce_100"},
        )
        self.assertEqual(ce.specversion, "1.0")
        self.assertEqual(ce.tenant_id, "tenant_alpha")

    def test_stream_constants_mapping(self):
        self.assertIn("flight", DOMAIN_STREAM_MAP)
        self.assertIn("hotel", DOMAIN_STREAM_MAP)
        self.assertIn("weather", DOMAIN_STREAM_MAP)
        self.assertIn("destination", DOMAIN_STREAM_MAP)
        self.assertIn("activities", DOMAIN_STREAM_MAP)
        self.assertIn("transport", DOMAIN_STREAM_MAP)
        self.assertIn("requirements", DOMAIN_STREAM_MAP)
