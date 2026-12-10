"""
Behavioral unit tests for Hotel Worker (event handling, fencing, and payload emission).
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.common.schemas import CloudEvent, HotelResultPayload, ProviderResult
from services.hotel_service import worker as hotel_worker


@pytest.mark.asyncio
async def test_hotel_worker_emits_live_hotel_result_payload_with_tenant():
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
            "dates": "2026-06-01 to 2026-06-05",
        },
    )

    live_res = ProviderResult(
        text="Hotel Information for Tokyo: 5-Star Grand Hotel ($300/night)",
        source="tavily_mcp",
        degraded=False,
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
        patch.object(
            hotel_worker, "db_update_domain_attempt_state", AsyncMock()
        ) as mock_attempt,
        patch.object(hotel_worker, "db_mark_event_processed", AsyncMock()) as mock_mark,
        patch.object(
            hotel_worker.provider, "search_hotels", AsyncMock(return_value=live_res)
        ) as mock_search,
        patch.object(hotel_worker.event_bus, "client", None),
        patch.object(hotel_worker.event_bus, "publish", AsyncMock()) as mock_pub,
        patch.object(hotel_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await hotel_worker.handle_planning_initiated(evt)
        mock_search.assert_awaited_once_with(
            query="Hotels in Tokyo",
            destination="Tokyo",
            dates="2026-06-01 to 2026-06-05",
            tenant_id="tenant_a",
        )
        mock_pub.assert_awaited_once()
        stream, out_event = mock_pub.call_args.args
        assert stream == hotel_worker.STREAM_OUT
        assert isinstance(out_event.data, HotelResultPayload)
        assert out_event.data.success is True
        assert out_event.data.degraded is False
        assert out_event.data.source == "tavily_mcp"
        assert out_event.data.tenant_id == "tenant_a"
        assert mock_attempt.await_count == 2
        mock_mark.assert_awaited_once_with(
            "tenant_a", "evt_ht_1", hotel_worker.CONSUMER_GROUP
        )


@pytest.mark.asyncio
async def test_hotel_worker_fences_cancelled_and_stale_workflows():
    evt = CloudEvent(
        id="evt_ht_cancel",
        source="/services/bff",
        type="com.travelbrain.trip.planning_initiated.v1",
        subject="cor_ht_cancel",
        data={
            "trip_id": "trip_ht_1",
            "correlation_id": "cor_ht_cancel",
            "user_id": "usr_1",
            "tenant_id": "tenant_a",
            "user_query": "Tokyo",
        },
    )

    # 1. Cancelled before provider call
    with (
        patch.object(
            hotel_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            hotel_worker, "db_is_workflow_cancelled", AsyncMock(return_value=True)
        ),
        patch.object(hotel_worker, "db_mark_event_processed", AsyncMock()) as mock_mark,
        patch.object(hotel_worker.provider, "search_hotels", AsyncMock()) as mock_get,
    ):
        await hotel_worker.handle_planning_initiated(evt)
        mock_get.assert_not_called()
        mock_mark.assert_awaited_once()

    # 2. Superseded (not current) before publish
    with (
        patch.object(
            hotel_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            hotel_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
        ),
        patch.object(
            hotel_worker, "db_is_workflow_current", AsyncMock(side_effect=[True, False])
        ),
        patch.object(hotel_worker, "db_update_domain_attempt_state", AsyncMock()),
        patch.object(
            hotel_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark2,
        patch.object(
            hotel_worker.provider,
            "search_hotels",
            AsyncMock(
                return_value=ProviderResult(
                    text="ok", source="tavily_mcp", degraded=False
                )
            ),
        ),
        patch.object(hotel_worker.event_bus, "client", None),
        patch.object(hotel_worker.event_bus, "publish", AsyncMock()) as mock_pub2,
        patch.object(hotel_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await hotel_worker.handle_planning_initiated(evt)
        mock_pub2.assert_not_called()
        mock_mark2.assert_awaited_once()
