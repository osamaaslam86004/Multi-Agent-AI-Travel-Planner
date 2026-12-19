"""Regression coverage for Phase 4 workflow fencing in the requirements agent."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from services.common.schemas import CloudEvent
from services.requirements_service import worker as requirements_worker


class TestRequirementsWorkerFencing(unittest.IsolatedAsyncioTestCase):
    async def test_uses_correlation_id_and_rechecks_before_publish(self) -> None:
        event = CloudEvent(
            id="evt_requirements_1",
            source="/tests",
            type="com.travelbrain.trip.planning.initiated.v1",
            data={
                "trip_id": "trip_1",
                "correlation_id": "cor_1",
                "attempt_id": "attempt_1",
                "tenant_id": "tenant_1",
                "user_id": "user_1",
                "user_query": "Travel requirements for Japan",
                "destination": "Japan",
                "origin_nationality": "US",
            },
        )
        provider_result = SimpleNamespace(
            model_dump=lambda mode=None: {},
            provider_id="official_gov_web_mcp",
            degraded=False,
            cached=False,
            status=SimpleNamespace(value="LIVE"),
            confidence_score=0.95,
            retrieved_at="2026-12-19T00:00:00+00:00",
            conflict_warnings=[],
            latency_ms=12.0,
        )
        with (
            patch.object(
                requirements_worker,
                "db_is_event_processed",
                AsyncMock(return_value=False),
            ),
            patch.object(
                requirements_worker,
                "db_is_workflow_cancelled",
                AsyncMock(side_effect=[False, False]),
            ) as cancelled,
            patch.object(
                requirements_worker,
                "db_is_workflow_current",
                AsyncMock(return_value=True),
            ) as current,
            patch.object(
                requirements_worker, "db_update_domain_attempt_state", AsyncMock()
            ),
            patch.object(requirements_worker, "db_mark_event_processed", AsyncMock()),
            patch.object(
                requirements_worker.provider,
                "search_requirements",
                AsyncMock(return_value=provider_result),
            ),
            patch.object(
                requirements_worker.event_bus, "publish", AsyncMock()
            ) as publish,
        ):
            await requirements_worker.process_planning_event(event.id, event)

        self.assertEqual(cancelled.await_args_list[0].args, ("tenant_1", "cor_1"))
        self.assertEqual(cancelled.await_args_list[1].args, ("tenant_1", "cor_1"))
        self.assertEqual(
            current.await_args_list[0].args,
            ("tenant_1", "trip_1", "cor_1"),
        )
        self.assertEqual(
            current.await_args_list[1].args,
            ("tenant_1", "trip_1", "cor_1"),
        )
        publish.assert_awaited_once()

    async def test_drops_result_if_workflow_is_cancelled_before_publish(self) -> None:
        event = CloudEvent(
            id="evt_requirements_cancelled",
            source="/tests",
            type="com.travelbrain.trip.planning.initiated.v1",
            data={
                "trip_id": "trip_1",
                "correlation_id": "cor_1",
                "attempt_id": "attempt_1",
                "tenant_id": "tenant_1",
                "user_id": "user_1",
                "user_query": "Travel requirements for Japan",
                "destination": "Japan",
                "origin_nationality": "US",
            },
        )
        provider_result = SimpleNamespace(
            model_dump=lambda mode=None: {},
            provider_id="official_gov_web_mcp",
            degraded=False,
            cached=False,
            status=SimpleNamespace(value="LIVE"),
            confidence_score=0.95,
            retrieved_at="2026-12-19T00:00:00+00:00",
            conflict_warnings=[],
            latency_ms=12.0,
        )
        with (
            patch.object(
                requirements_worker,
                "db_is_event_processed",
                AsyncMock(return_value=False),
            ),
            patch.object(
                requirements_worker,
                "db_is_workflow_cancelled",
                AsyncMock(side_effect=[False, True]),
            ),
            patch.object(
                requirements_worker,
                "db_is_workflow_current",
                AsyncMock(return_value=True),
            ),
            patch.object(
                requirements_worker, "db_update_domain_attempt_state", AsyncMock()
            ),
            patch.object(requirements_worker, "db_mark_event_processed", AsyncMock()),
            patch.object(
                requirements_worker.provider,
                "search_requirements",
                AsyncMock(return_value=provider_result),
            ),
            patch.object(
                requirements_worker.event_bus, "publish", AsyncMock()
            ) as publish,
        ):
            await requirements_worker.process_planning_event(event.id, event)

        publish.assert_not_awaited()
