"""Behavioral unit tests for Weather Worker (event handling, fencing, and payload emission)."""

from unittest.mock import AsyncMock, patch

try:
    import pytest
except ImportError:

    class _PytestMock:
        class mark:
            @staticmethod
            def asyncio(func):
                return func

        @staticmethod
        def fixture(*args, **kwargs):
            def decorator(func):
                return func

            return decorator

    pytest = _PytestMock()

from services.common.schemas import CloudEvent, ProviderResult, WeatherResultPayload
from services.weather_service import worker as weather_worker


@pytest.mark.asyncio
async def test_weather_worker_emits_live_weather_result_payload_with_tenant():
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
            "user_query": "5 days in Tokyo",
            "destination": "Tokyo",
            "dates": "2026-05-01 to 2026-05-05",
        },
    )
    live_res = ProviderResult(
        text="Weather Forecast for 'Tokyo': clear sky, 20C",
        source="openweather_mcp",
        degraded=False,
    )
    with (
        patch.object(
            weather_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            weather_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
        ),
        patch.object(
            weather_worker, "db_is_workflow_current", AsyncMock(return_value=True)
        ),
        patch.object(
            weather_worker, "db_update_domain_attempt_state", AsyncMock()
        ) as mock_attempt,
        patch.object(
            weather_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark,
        patch.object(
            weather_worker.provider, "get_weather", AsyncMock(return_value=live_res)
        ) as mock_get_weather,
        patch.object(weather_worker.event_bus, "client", None),
        patch.object(weather_worker.event_bus, "publish", AsyncMock()) as mock_pub,
        patch.object(weather_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await weather_worker.handle_planning_initiated(evt)
        mock_get_weather.assert_awaited_once_with(
            query="5 days in Tokyo",
            destination="Tokyo",
            dates="2026-05-01 to 2026-05-05",
            tenant_id="tenant_a",
        )
        mock_pub.assert_awaited_once()
        stream, out_event = mock_pub.call_args.args
        assert stream == weather_worker.STREAM_OUT
        assert isinstance(out_event.data, WeatherResultPayload)
        assert out_event.data.success is True
        assert out_event.data.degraded is False
        assert out_event.data.source == "openweather_mcp"
        assert out_event.data.tenant_id == "tenant_a"
        assert mock_attempt.await_count == 2
        mock_mark.assert_awaited_once_with(
            "tenant_a", "evt_wt_1", weather_worker.CONSUMER_GROUP
        )


@pytest.mark.asyncio
async def test_weather_worker_fences_cancelled_and_stale_workflows():
    evt = CloudEvent(
        id="evt_wt_cancel",
        source="/services/bff",
        type="com.travelbrain.trip.planning_initiated.v1",
        subject="cor_wt_cancel",
        data={
            "trip_id": "trip_wt_1",
            "correlation_id": "cor_wt_cancel",
            "user_id": "usr_1",
            "tenant_id": "tenant_a",
            "user_query": "Tokyo",
        },
    )
    # 1. Cancelled before provider call
    with (
        patch.object(
            weather_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            weather_worker, "db_is_workflow_cancelled", AsyncMock(return_value=True)
        ),
        patch.object(
            weather_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark,
        patch.object(weather_worker.provider, "get_weather", AsyncMock()) as mock_get,
    ):
        await weather_worker.handle_planning_initiated(evt)
        mock_get.assert_not_called()
        mock_mark.assert_awaited_once()
    # 2. Superseded (not current) before publish
    with (
        patch.object(
            weather_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            weather_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
        ),
        patch.object(
            weather_worker,
            "db_is_workflow_current",
            AsyncMock(side_effect=[True, False]),
        ),
        patch.object(weather_worker, "db_update_domain_attempt_state", AsyncMock()),
        patch.object(
            weather_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark2,
        patch.object(
            weather_worker.provider,
            "get_weather",
            AsyncMock(
                return_value=ProviderResult(
                    text="ok", source="openweather_mcp", degraded=False
                )
            ),
        ),
        patch.object(weather_worker.event_bus, "client", None),
        patch.object(weather_worker.event_bus, "publish", AsyncMock()) as mock_pub2,
        patch.object(weather_worker.event_bus, "publish_progress", AsyncMock()),
    ):
        await weather_worker.handle_planning_initiated(evt)
        mock_pub2.assert_not_called()
        mock_mark2.assert_awaited_once()
