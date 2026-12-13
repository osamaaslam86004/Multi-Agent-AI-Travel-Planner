"""
Integration tests for Hotel Agent Worker (Section 13.4 - test_hotel_agent.py).
"""

import unittest

from services.hotel_service import worker as hotel_worker


class TestHotelAgentWorkerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_hotel_worker_cloudevent_processing(self):
        event = {
            "id": "evt-ht-001",
            "type": "com.travelbrain.trip.planning.initiated",
            "tenant_id": "tenant_alpha",
            "data": {
                "trip_id": "trip_ht_100",
                "destination": "Tokyo",
                "requested_domains": ["hotel"],
            },
        }
        res = await hotel_worker.process_hotel_event(event)
        self.assertTrue(res)
