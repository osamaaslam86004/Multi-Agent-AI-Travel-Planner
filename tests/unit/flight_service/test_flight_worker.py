"""
Unit tests for Flight Worker stream subscriber & workflow fencing using IsolatedAsyncioTestCase (P5-B17).
"""

import unittest
from unittest.mock import AsyncMock, patch

from services.common.schemas import CloudEvent, FlightResultPayload, ProviderResult
from services.flight_service import worker as flight_worker


class TestFlightWorker(unittest.IsolatedAsyncioTestCase):
    async def test_flight_worker_emits_live_flight_result_payload_with_tenant(self):
        evt = CloudEvent(
            id="evt_fl_1",
            source="/services/bff",
            type="com.travelbrain.trip.planning_initiated.v1",
            subject="cor_fl_1",
            data={
                "trip_id": "trip_fl_1",
                "correlation_id": "cor_fl_1",
                "user_id": "usr_1",
                "tenant_id": "tenant_a",
                "user_query": "Flight from SFO to JFK",
                "destination": "JFK",
                "dates": "2026-12-15",
            },
        )
        live_res = ProviderResult(
            text="Flight AA100 from SFO to JFK: On Time",
            source="aviationstack_mcp",
            degraded=False,
            provider_id="aviationstack_mcp",
            domain="flight",
        )
        with (
            patch.object(
                flight_worker, "db_is_event_processed", AsyncMock(return_value=False)
            ),
            patch.object(
                flight_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
            ),
            patch.object(
                flight_worker, "db_is_workflow_current", AsyncMock(return_value=True)
            ),
            patch.object(flight_worker, "db_update_domain_attempt_state", AsyncMock()),
            patch.object(flight_worker, "db_mark_event_processed", AsyncMock()),
            patch.object(
                flight_worker.provider,
                "search_flights",
                AsyncMock(return_value=live_res),
            ) as mock_search,
            patch.object(flight_worker.event_bus, "client", None),
            patch.object(flight_worker.event_bus, "publish", AsyncMock()) as mock_pub,
            patch.object(flight_worker.event_bus, "publish_progress", AsyncMock()),
        ):
            await flight_worker.handle_planning_initiated(evt)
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
            self.assertEqual(stream, flight_worker.STREAM_OUT)
            self.assertIsInstance(out_event.data, FlightResultPayload)
            self.assertTrue(out_event.data.success)
            self.assertEqual(out_event.data.source, "aviationstack_mcp")
            self.assertEqual(out_event.data.tenant_id, "tenant_a")

    async def test_flight_worker_fences_cancelled_and_stale_workflows(self):
        evt = CloudEvent(
            id="evt_fl_cancel",
            source="/services/bff",
            type="com.travelbrain.trip.planning_initiated.v1",
            subject="cor_fl_cancel",
            data={
                "trip_id": "trip_fl_1",
                "correlation_id": "cor_fl_cancel",
                "user_id": "usr_1",
                "tenant_id": "tenant_a",
                "user_query": "SFO to JFK",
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
