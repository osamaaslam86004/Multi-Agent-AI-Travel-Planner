"""
Integration tests for Weather Agent Worker (Section 13.4 - test_weather_agent.py).
"""

import unittest

from services.weather_service import worker as weather_worker


class TestWeatherAgentWorkerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_weather_worker_processing(self):
        event = {
            "id": "evt-wt-001",
            "type": "com.travelbrain.trip.planning.initiated",
            "tenant_id": "tenant_alpha",
            "data": {
                "trip_id": "trip_wt_100",
                "destination": "London",
                "requested_domains": ["weather"],
            },
        }
        res = await weather_worker.process_weather_event(event)
        self.assertTrue(res)
