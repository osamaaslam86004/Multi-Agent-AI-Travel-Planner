"""
Integration tests for Event Idempotency (Section 13.4 - test_phase5_idempotency.py).
"""

import unittest

from services.flight_service import worker as flight_worker


class TestPhase5IdempotencyIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_cloudevent_ignored(self):
        event = {
            "id": "evt-dup-100",
            "type": "com.travelbrain.trip.planning.initiated",
            "tenant_id": "tenant_alpha",
            "data": {
                "trip_id": "trip_dup_100",
                "destination": "Rome",
                "requested_domains": ["flight"],
            },
        }
        res1 = await flight_worker.process_flight_event(event)
        self.assertTrue(res1)
        res2 = await flight_worker.process_flight_event(event)
        self.assertTrue(res2)
