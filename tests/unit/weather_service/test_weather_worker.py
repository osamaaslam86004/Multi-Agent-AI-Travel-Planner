"""
Unit tests for Weather Worker stream subscriber.
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.schemas import CloudEvent, ProviderResult, WeatherResultPayload
from services.weather_service import worker as weather_worker


class TestWeatherWorker(unittest.IsolatedAsyncioTestCase):
    async def test_weather_worker_emits_live_weather_result_payload_with_tenant(self):
        evt = CloudEvent(
            id="evt_wt_1",
            source="/services/bff",
            type="com.travelbrain.trip.planning_initiated.v1",
            subject="cor_wt_1",
            data={
                "trip_id": "trip_wt_1",
                "correlation_id": "cor_wt_1",
                "user_id": "usr_1",
                "tenant_id": "tenant_a",
                "user_query": "Tokyo Weather",
                "destination": "Tokyo",
            },
        )
        live_res = ProviderResult(
            text="Tokyo: 20C Clear",
            source="openweather_mcp",
            degraded=False,
            provider_id="openweather_mcp",
            domain="weather",
        )
        with (
            patch.object(
                weather_worker, "db_is_event_processed", AsyncMock(return_value=False)
            ),
            patch.object(
                weather_worker,
                "db_is_workflow_cancelled",
                AsyncMock(return_value=False),
            ),
            patch.object(
                weather_worker, "db_is_workflow_current", AsyncMock(return_value=True)
            ),
            patch.object(weather_worker, "db_update_domain_attempt_state", AsyncMock()),
            patch.object(weather_worker, "db_mark_event_processed", AsyncMock()),
            patch.object(
                weather_worker.provider, "get_weather", AsyncMock(return_value=live_res)
            ) as mock_get,
            patch.object(weather_worker.event_bus, "client", None),
            patch.object(weather_worker.event_bus, "publish", AsyncMock()) as mock_pub,
            patch.object(weather_worker.event_bus, "publish_progress", AsyncMock()),
        ):
            await weather_worker.handle_planning_initiated(evt)
            mock_get.assert_awaited_once()
            provider_call = mock_get.await_args.kwargs
            self.assertEqual(provider_call["tenant_id"], "tenant_a")
            self.assertEqual(provider_call["context"].trip_id, evt.data["trip_id"])
            self.assertEqual(
                provider_call["context"].correlation_id, evt.data["correlation_id"]
            )
            self.assertEqual(provider_call["context"].event_id, evt.id)
            mock_pub.assert_awaited_once()
            stream, out_event = mock_pub.call_args.args
            self.assertEqual(stream, weather_worker.STREAM_OUT)
            self.assertIsInstance(out_event.data, WeatherResultPayload)
            self.assertTrue(out_event.data.success)
            self.assertEqual(out_event.data.tenant_id, "tenant_a")
