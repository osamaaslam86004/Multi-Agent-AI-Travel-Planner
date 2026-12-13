"""
Integration tests for Flight Agent Worker (Section 13.4 - test_flight_agent.py).
"""

import unittest

from services.flight_service import worker as flight_worker


class TestFlightAgentWorkerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_flight_worker_cloudevent_processing(self):
        event = {
            "id": "evt-fl-001",
            "type": "com.travelbrain.trip.planning.initiated",
            "tenant_id": "tenant_alpha",
            "data": {
                "trip_id": "trip_fl_100",
                "destination": "Paris",
                "origin": "NYC",
                "requested_domains": ["flight"],
            },
        }
        res = await flight_worker.process_flight_event(event)
        self.assertTrue(res)
