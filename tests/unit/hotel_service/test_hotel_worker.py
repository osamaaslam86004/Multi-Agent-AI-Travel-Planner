"""
Unit tests for Hotel Worker stream subscriber.
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.schemas import CloudEvent, HotelResultPayload, ProviderResult
from services.hotel_service import worker as hotel_worker


class TestHotelWorker(unittest.IsolatedAsyncioTestCase):
    async def test_hotel_worker_emits_live_hotel_result_payload_with_tenant(self):
        evt = CloudEvent(
            id="evt_ht_1",
            source="/services/bff",
            type="com.travelbrain.trip.planning_initiated.v1",
            subject="cor_ht_1",
            data={
                "trip_id": "trip_ht_1",
                "correlation_id": "cor_ht_1",
                "user_id": "usr_1",
                "tenant_id": "tenant_a",
                "user_query": "Hotels in Tokyo",
                "destination": "Tokyo",
            },
        )
        live_res = ProviderResult(
            text="Tokyo Grand Hotel",
            source="tavily_mcp",
            degraded=False,
            provider_id="tavily_mcp",
            domain="hotel",
        )
        with (
            patch.object(
                hotel_worker, "db_is_event_processed", AsyncMock(return_value=False)
            ),
            patch.object(
                hotel_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
            ),
            patch.object(
                hotel_worker, "db_is_workflow_current", AsyncMock(return_value=True)
            ),
            patch.object(hotel_worker, "db_update_domain_attempt_state", AsyncMock()),
            patch.object(hotel_worker, "db_mark_event_processed", AsyncMock()),
            patch.object(
                hotel_worker.provider, "search_hotels", AsyncMock(return_value=live_res)
            ) as mock_search,
            patch.object(hotel_worker.event_bus, "client", None),
            patch.object(hotel_worker.event_bus, "publish", AsyncMock()) as mock_pub,
            patch.object(hotel_worker.event_bus, "publish_progress", AsyncMock()),
        ):
            await hotel_worker.handle_planning_initiated(evt)
            mock_search.assert_awaited_once()
            provider_call = mock_search.await_args.kwargs
            self.assertEqual(provider_call["tenant_id"], "tenant_a")
            self.assertEqual(provider_call["context"].trip_id, evt.data["trip_id"])
            self.assertEqual(
                provider_call["context"].correlation_id, evt.data["correlation_id"]
            )
            self.assertEqual(provider_call["context"].event_id, evt.id)
            mock_pub.assert_awaited_once()
            stream, out_event = mock_pub.call_args.args
            self.assertEqual(stream, hotel_worker.STREAM_OUT)
            self.assertIsInstance(out_event.data, HotelResultPayload)
            self.assertTrue(out_event.data.success)
            self.assertEqual(out_event.data.tenant_id, "tenant_a")
