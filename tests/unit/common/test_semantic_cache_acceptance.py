"""Acceptance-gate and durable invalidation publisher tests."""

from __future__ import annotations

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from services.common.cache.acceptance import evaluate_semantic_cache_acceptance
from services.common.cache.invalidation_events import publish_semantic_cache_invalidation


class TestSemanticCacheAcceptance(IsolatedAsyncioTestCase):
    async def test_acceptance_gate_fails_closed_without_database(self) -> None:
        with patch(
            "services.common.cache.acceptance.init_db_pool", new=AsyncMock(return_value=None)
        ):
            result = await evaluate_semantic_cache_acceptance()
        self.assertFalse(result["passed"])
        self.assertEqual(result["reason"], "database_unavailable")

    async def test_invalidation_publisher_persists_to_outbox(self) -> None:
        with patch(
            "services.common.cache.invalidation_events.write_outbox",
            new=AsyncMock(return_value="outbox-123"),
        ) as write_outbox:
            result = await publish_semantic_cache_invalidation(
                "user.preferences.updated",
                tenant_id="tenant-1",
                user_id="user-1",
                reason="preferences_updated",
            )
        self.assertEqual(result, "outbox-123")
        kwargs = write_outbox.await_args.kwargs
        self.assertEqual(kwargs["tenant_id"], "tenant-1")
        self.assertEqual(kwargs["stream_name"], "stream:travel:cache:invalidation")
        self.assertEqual(kwargs["payload"]["user_id"], "user-1")

    async def test_invalidation_publisher_rejects_missing_tenant(self) -> None:
        with self.assertRaises(ValueError):
            await publish_semantic_cache_invalidation(
                "user.preferences.updated", tenant_id=" ", user_id="user-1"
            )

    async def test_acceptance_gate_requires_all_aggregate_thresholds(self) -> None:
        from contextlib import asynccontextmanager
        from datetime import UTC, datetime, timedelta

        now = datetime.now(UTC)

        class FakeCursor:
            def __init__(self) -> None:
                self.result = (
                    1000,
                    1000,
                    0.996,
                    0.0,
                    120.0,
                    35.0,
                    now - timedelta(days=13),
                    now,
                    14,
                )
                self.executed: list[tuple[str, object]] = []

            async def execute(self, query: str, params: object = None) -> None:
                self.executed.append((query, params))

            async def fetchone(self) -> tuple[object, ...]:
                return self.result

        class FakeConnection:
            def __init__(self) -> None:
                self.fake_cursor = FakeCursor()

            @asynccontextmanager
            async def cursor(self):
                yield self.fake_cursor

        connection = FakeConnection()

        @asynccontextmanager
        async def fake_admin_conn(**_kwargs):
            yield connection

        with (
            patch(
                "services.common.cache.acceptance.init_db_pool",
                new=AsyncMock(return_value=object()),
            ),
            patch(
                "services.common.cache.acceptance.get_admin_conn",
                side_effect=fake_admin_conn,
            ),
        ):
            result = await evaluate_semantic_cache_acceptance(now=now)

        self.assertTrue(result["passed"])
        self.assertEqual(result["adjudicated_pair_count"], 1000)
        self.assertEqual(len(connection.fake_cursor.executed), 2)
