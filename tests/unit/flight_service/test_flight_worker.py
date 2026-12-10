"""
Behavioral unit tests for Flight Worker (event handling, fencing, and payload emission).
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.common.schemas import CloudEvent, FlightResultPayload, ProviderResult
from services.flight_service import worker as flight_worker


@pytest.mark.asyncio
async def test_flight_worker_emits_live_flight_result_payload_with_tenant():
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
        patch.object(
            flight_worker, "db_update_domain_attempt_state", AsyncMock()
        ) as mock_attempt,
        patch.object(
            flight_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark,
        patch.object(
            flight_worker.provider, "search_flights", AsyncMock(return_value=live_res)
        ) as mock_search,
        patch.object(flight_worker.event_bus, "client", None),
        patch.object(flight_worker.event_bus, "publish", AsyncMock()) as mock_pub,
        patch.object(flight_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await flight_worker.handle_planning_initiated(evt)
        mock_search.assert_awaited_once_with(
            query="Flight from SFO to JFK",
            departure_city=None,
            destination="JFK",
            dates="2026-12-15",
            tenant_id="tenant_a",
        )
        mock_pub.assert_awaited_once()
        stream, out_event = mock_pub.call_args.args
        assert stream == flight_worker.STREAM_OUT
        assert isinstance(out_event.data, FlightResultPayload)
        assert out_event.data.success is True
        assert out_event.data.degraded is False
        assert out_event.data.source == "aviationstack_mcp"
        assert out_event.data.tenant_id == "tenant_a"
        assert mock_attempt.await_count == 2
        mock_mark.assert_awaited_once_with(
            "tenant_a", "evt_fl_1", flight_worker.CONSUMER_GROUP
        )


@pytest.mark.asyncio
async def test_flight_worker_fences_cancelled_and_stale_workflows():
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
    # 1. Cancelled before provider call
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

    # 2. Superseded (not current) before publish
    with (
        patch.object(
            flight_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            flight_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
        ),
        patch.object(
            flight_worker,
            "db_is_workflow_current",
            AsyncMock(side_effect=[True, False]),
        ),
        patch.object(flight_worker, "db_update_domain_attempt_state", AsyncMock()),
        patch.object(
            flight_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark2,
        patch.object(
            flight_worker.provider,
            "search_flights",
            AsyncMock(
                return_value=ProviderResult(
                    text="ok", source="aviationstack_mcp", degraded=False
                )
            ),
        ),
        patch.object(flight_worker.event_bus, "client", None),
        patch.object(flight_worker.event_bus, "publish", AsyncMock()) as mock_pub2,
        patch.object(flight_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await flight_worker.handle_planning_initiated(evt)
        mock_pub2.assert_not_called()
        mock_mark2.assert_awaited_once()
