"""
Integration tests for Backward Compatibility with Phase 1–4 Events and Legacy Fields (Section 13.4 - test_phase5_backward_compatibility.py).
"""

import unittest

from services.contracts.events import CloudEvent


class TestPhase5BackwardCompatibilityIntegration(unittest.TestCase):
    def test_legacy_cloudevent_parsing(self):
        legacy_event_json = {
            "specversion": "1.0",
            "id": "legacy-evt-001",
            "source": "/bff-gateway/planning",
            "type": "com.travelbrain.trip.planning.initiated",
            "datacontenttype": "application/json",
            "tenant_id": "legacy-tenant",
            "data": {
                "trip_id": "trip_legacy_101",
                "destination": "Paris",
            },
        }
        ce = CloudEvent.model_validate(legacy_event_json)
        self.assertEqual(ce.id, "legacy-evt-001")
        self.assertEqual(ce.tenant_id, "legacy-tenant")
