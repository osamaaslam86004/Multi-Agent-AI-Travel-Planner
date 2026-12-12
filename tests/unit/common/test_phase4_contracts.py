"""Non-HA regression tests for Phase 4 trip lifecycle, event idempotency,
cancellation fencing, workflow recovery, and DLQ replay contracts.
"""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.common import db
from services.common.schemas import CloudEvent
from services.flight_service import worker as flight_worker
from services.synthesis_service import worker as synthesis_worker
from services.synthesis_service.barrier import BarrierStateMachine
from services.trip_store import recovery as trip_recovery
from services.trip_store import worker as trip_store_worker

try:
    from tools import dlq_replay
except (ImportError, AttributeError):
    import importlib.util
    import os

    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
    spec = importlib.util.spec_from_file_location(
        "dlq_replay", os.path.join(root_dir, "tools/dlq_replay.py")
    )
    dlq_replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dlq_replay)


@pytest.fixture(autouse=True)
def _reset_in_memory_trips():
    db._in_memory_db["trips"].clear()
    db._in_memory_db["outbox"].clear()
    db._in_memory_db["trip_events"].clear()
    yield
    db._in_memory_db["trips"].clear()
    db._in_memory_db["outbox"].clear()
    db._in_memory_db["trip_events"].clear()


class FakeRedisBarrier:
    """Minimal in-memory Redis mock supporting hash + zset + Lua eval for BarrierStateMachine."""

    def __init__(self):
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    async def hget(self, key: str, field: str):
        return self.hashes.get(key, {}).get(field)

    async def hsetnx(self, key: str, field: str, value: str) -> int:
        h = self.hashes.setdefault(key, {})
        if field in h:
            return 0
        h[field] = value
        return 1

    async def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        mapping: dict | None = None,
    ):
        h = self.hashes.setdefault(key, {})
        if mapping:
            for k, v in mapping.items():
                h[k] = str(v)
        elif field is not None:
            h[field] = str(value)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        z = self.zsets.setdefault(key, {})
        z.update(mapping)
        return len(mapping)

    async def zrem(self, key: str, member: str) -> int:
        z = self.zsets.get(key, {})
        return 1 if z.pop(member, None) is not None else 0

    async def zrangebyscore(self, key: str, min: float, max: float) -> list[str]:
        return [m for m, s in self.zsets.get(key, {}).items() if min <= s <= max]

    async def eval(self, script: str, numkeys: int, *args):
        barrier_key, deadline_zset = args[0], args[1]
        if "CANCELLED" in script and "ZREM" in script:
            member, now_str, reason = args[2], args[3], args[4]
            h = self.hashes.setdefault(barrier_key, {})
            if h.get("status") == "DONE":
                return "DONE"
            h["status"] = "CANCELLED"
            h["cancelled_at"] = now_str
            h["cancel_reason"] = reason
            self.zsets.get(deadline_zset, {}).pop(member, None)
            return "CANCELLED"
        # CLAIM_BARRIER_LUA
        force_partial, now_str = args[3], args[4]
        h = self.hashes.get(barrier_key, {})
        if h.get("status") in ("SYNTHESIZING", "DONE", "CANCELLED"):
            return 0
        if not h.get("user_query"):
            return 0
        has_all = all(
            k in h for k in ("flight_results", "hotel_results", "weather_results")
        )
        if has_all or force_partial == "true":
            h["status"] = "SYNTHESIZING"
            h["synthesis_started_at"] = now_str
            return 1
        return 0


# ---------------------------------------------------------------------------
# 1. Durable Draft Creation, State Transitions & Conflict Rejection
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_durable_draft_transitions_archive_restore_and_conflicts():
    with patch.object(db, "init_db_pool", AsyncMock(return_value=None)):
        draft = await db.db_create_draft_trip(
            tenant_id="tenant_a",
            user_id="usr_1",
            title="Kyoto Spring",
            destination="Kyoto",
            user_query="Plan 4 days in Kyoto",
        )
        assert draft["status"] == "DRAFT"
        assert draft["lock_version"] == 1
        trip_id = draft["trip_id"]
        # Valid transition: DRAFT -> PLANNING -> COMPLETED
        planning = await db.transition_trip(
            tenant_id="tenant_a",
            trip_id=trip_id,
            expected_status="DRAFT",
            new_status="PLANNING",
            actor_user_id="usr_1",
            correlation_id="cor_run1",
        )
        assert planning["status"] == "PLANNING"
        assert planning["active_correlation_id"] == "cor_run1"
        assert planning["lock_version"] == 2
        completed = await db.transition_trip(
            tenant_id="tenant_a",
            trip_id=trip_id,
            expected_status="PLANNING",
            new_status="COMPLETED",
            actor_user_id="system",
        )
        assert completed["status"] == "COMPLETED"
        assert completed["active_correlation_id"] is None
        assert completed["lock_version"] == 3
        # Conflict rejection: stale expected_status ("PLANNING") fails CAS
        with pytest.raises(db.TripStateConflictError):
            await db.transition_trip(
                tenant_id="tenant_a",
                trip_id=trip_id,
                expected_status="PLANNING",
                new_status="PARTIAL",
                actor_user_id="system",
            )
        # Invalid matrix transition raises ValueError
        with pytest.raises(ValueError):
            await db.transition_trip(
                tenant_id="tenant_a",
                trip_id=trip_id,
                expected_status="COMPLETED",
                new_status="DRAFT",
                actor_user_id="usr_1",
            )
        # Archive & restore preserves prior status
        archived = await db.db_archive_trip("tenant_a", trip_id, "usr_1")
        assert archived["status"] == "ARCHIVED"
        restored = await db.db_restore_trip("tenant_a", trip_id, "usr_1")
        assert restored["status"] == "COMPLETED"


# ---------------------------------------------------------------------------
# 2. Duplicate Planning Requests & Event Idempotency
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_duplicate_planning_request_deduplicated_by_idempotency_key():
    mock_cur = AsyncMock()
    mock_cur.fetchone = AsyncMock(
        return_value=(
            "att_existing",
            "trip_1",
            "cor_existing",
            "RUNNING",
            1,
            "PLANNING",
            2,
        )
    )
    mock_conn = MagicMock()
    mock_conn.transaction.return_value.__aenter__ = AsyncMock(return_value=None)
    mock_conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    mock_conn.cursor.return_value.__aenter__ = AsyncMock(return_value=mock_cur)
    mock_conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    @asynccontextmanager
    async def _fake_tenant_conn(tenant_id, **kwargs):
        yield mock_conn

    with (
        patch.object(db, "init_db_pool", AsyncMock(return_value=object())),
        patch.object(db, "get_tenant_conn", _fake_tenant_conn),
    ):
        res = await db.db_start_trip_planning(
            tenant_id="tenant_a",
            user_id="usr_1",
            trip_id="trip_1",
            idempotency_key="idem_dup_123",
        )
    assert res["attempt_id"] == "att_existing"
    assert res["correlation_id"] == "cor_existing"
    assert res["status"] == "PLANNING"


@pytest.mark.asyncio
async def test_barrier_init_idempotent_and_trip_store_skips_duplicate_event():
    r = FakeRedisBarrier()
    bm = BarrierStateMachine(r)
    await bm.init_barrier("cor_1", "Paris", tenant_id="tenant_a")
    await bm.record_agent_result("cor_1", "flight", "F", tenant_id="tenant_a")
    await bm.record_agent_result("cor_1", "hotel", "H", tenant_id="tenant_a")
    await bm.record_agent_result("cor_1", "weather", "W", tenant_id="tenant_a")
    assert await bm.try_claim_synthesis("cor_1", tenant_id="tenant_a") is True
    await bm.mark_done("cor_1", tenant_id="tenant_a")
    # Re-delivery of planning.initiated must NOT reset DONE barrier
    await bm.init_barrier("cor_1", "Paris", tenant_id="tenant_a")
    data = await bm.get_barrier_data("cor_1", tenant_id="tenant_a")
    assert data["status"] == "DONE"
    # Trip store consumer skips duplicate CloudEvent ID
    evt = CloudEvent(
        id="evt_dup_99",
        source="/services/synthesis",
        type="com.travelbrain.synthesis.completed.v1",
        subject="cor_1",
        data={"correlation_id": "cor_1", "tenant_id": "tenant_a", "trip_id": "trip_1"},
    )
    with (
        patch.object(
            trip_store_worker, "db_is_event_processed", AsyncMock(return_value=True)
        ),
        patch.object(
            trip_store_worker, "upsert_trip_result", AsyncMock()
        ) as mock_upsert,
    ):
        await trip_store_worker.handle_synthesis_completed(evt)
        mock_upsert.assert_not_called()


# ---------------------------------------------------------------------------
# 3. Cancellation & Execution Fencing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancellation_fencing_across_barrier_and_workers():
    r = FakeRedisBarrier()
    bm = BarrierStateMachine(r)
    await bm.init_barrier("cor_cancel", "Rome", tenant_id="tenant_a", trip_id="trip_x")
    res = await bm.cancel("cor_cancel", tenant_id="tenant_a", reason="user_abort")
    assert res == "CANCELLED"
    assert "tenant_a:cor_cancel" not in r.zsets.get("barrier:deadlines", {})
    assert (
        await bm.try_claim_synthesis(
            "cor_cancel", force_partial=True, tenant_id="tenant_a"
        )
        is False
    )
    # DB cancellation & workflow fencing checks
    with patch.object(db, "init_db_pool", AsyncMock(return_value=None)):
        draft = await db.db_create_draft_trip(
            tenant_id="tenant_a", user_id="usr_1", title="Rome", user_query="Rome"
        )
        await db.transition_trip(
            tenant_id="tenant_a",
            trip_id=draft["trip_id"],
            expected_status="DRAFT",
            new_status="PLANNING",
            actor_user_id="usr_1",
            correlation_id="cor_cancel",
        )
        cancelled = await db.db_cancel_trip_planning(
            "tenant_a", draft["trip_id"], "usr_1", "user_abort"
        )
        assert cancelled["status"] == "CANCELLED"
        assert await db.db_is_workflow_cancelled("tenant_a", "cor_cancel") is True
        assert (
            await db.db_is_workflow_current("tenant_a", draft["trip_id"], "cor_cancel")
            is False
        )
    # Flight worker fences cancelled workflow before doing work
    flight_evt = CloudEvent(
        id="evt_fl_cancel",
        source="/services/bff",
        type="com.travelbrain.trip.planning_initiated.v1",
        subject="cor_cancel",
        data={
            "trip_id": "trip_x",
            "correlation_id": "cor_cancel",
            "tenant_id": "tenant_a",
            "user_query": "Rome",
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
        await flight_worker.handle_planning_initiated(flight_evt)
        mock_search.assert_not_called()
        mock_mark.assert_awaited_once()
    # Trip store worker fences superseded correlation_id before upsert
    synth_evt = CloudEvent(
        id="evt_stale_synth",
        source="/services/synthesis",
        type="com.travelbrain.synthesis.completed.v1",
        subject="cor_old",
        data={
            "correlation_id": "cor_old",
            "tenant_id": "tenant_a",
            "trip_id": "trip_x",
        },
    )
    with (
        patch.object(
            trip_store_worker, "db_is_event_processed", AsyncMock(return_value=False)
        ),
        patch.object(
            trip_store_worker, "db_is_workflow_cancelled", AsyncMock(return_value=False)
        ),
        patch.object(
            trip_store_worker, "db_is_workflow_current", AsyncMock(return_value=False)
        ),
        patch.object(
            trip_store_worker, "db_mark_event_processed", AsyncMock()
        ) as mock_mark_ts,
        patch.object(
            trip_store_worker, "upsert_trip_result", AsyncMock()
        ) as mock_upsert_ts,
    ):
        await trip_store_worker.handle_synthesis_completed(synth_evt)
        mock_upsert_ts.assert_not_called()
        mock_mark_ts.assert_awaited_once()
    # Synthesis worker fences cancelled barrier before LLM call
    synthesis_worker.barrier_sm = bm
    with (
        patch.object(
            synthesis_worker, "db_is_workflow_cancelled", AsyncMock(return_value=True)
        ),
        patch.object(
            synthesis_worker.engine, "synthesize_plan", AsyncMock()
        ) as mock_synth,
    ):
        await synthesis_worker.execute_synthesis("cor_cancel", tenant_id="tenant_a")
        mock_synth.assert_not_called()


# ---------------------------------------------------------------------------
# 4. Stale Workflow Recovery & DLQ Replay Eligibility / Cap
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_reconcile_stale_workflows_redispatch_cancel_and_exhaustion():
    # Row 1: CANCELLED trip -> must not revive, marks attempt CANCELLED
    # Row 2: PLANNING trip with missing flight & retry budget remaining -> re-dispatches
    # Row 3: PLANNING trip with exhausted retry budget & partial barrier -> transitions to PARTIAL
    rows = [
        (
            "att_c",
            "tenant_a",
            "trip_c",
            "cor_c",
            "idem_c",
            "RUNNING",
            ["flight", "hotel", "weather", "synthesis"],
            {},
            1,
            "usr_1",
            "CANCELLED",
            None,
            "Paris",
            2,
        ),
        (
            "att_r",
            "tenant_a",
            "trip_r",
            "cor_r",
            "idem_r",
            "RUNNING",
            ["flight", "hotel", "weather", "synthesis"],
            {
                "hotel": {"status": "COMPLETED", "attempt_count": 1},
                "weather": {"status": "COMPLETED", "attempt_count": 1},
            },
            1,
            "usr_1",
            "PLANNING",
            "cor_r",
            "Tokyo",
            2,
        ),
        (
            "att_e",
            "tenant_a",
            "trip_e",
            "cor_e",
            "idem_e",
            "RUNNING",
            ["flight", "hotel", "weather", "synthesis"],
            {
                "flight": {"status": "FAILED", "attempt_count": 3},
                "hotel": {"status": "COMPLETED", "attempt_count": 1},
                "weather": {"status": "COMPLETED", "attempt_count": 1},
            },
            3,
            "usr_1",
            "PLANNING",
            "cor_e",
            "London",
            2,
        ),
    ]
    mock_cur = AsyncMock()
    mock_cur.fetchall = AsyncMock(return_value=rows)
    mock_cur.execute = AsyncMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__aenter__ = AsyncMock(return_value=mock_cur)
    mock_conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    @asynccontextmanager
    async def _fake_admin_conn(**kwargs):
        yield mock_conn

    fake_redis = MagicMock()
    fake_redis.hget = AsyncMock(return_value=None)
    fake_redis.hgetall = AsyncMock(return_value={"hotel_results": "ok"})
    fake_redis.xpending = AsyncMock(return_value={"pending": 1})
    fake_redis.xautoclaim = AsyncMock(
        return_value=("0-0", [("1-0", {"event": "{}"})], [])
    )
    with (
        patch.object(trip_recovery, "init_db_pool", AsyncMock(return_value=object())),
        patch.object(trip_recovery, "get_admin_conn", _fake_admin_conn),
        patch.object(trip_recovery, "transition_trip", AsyncMock()) as mock_trans,
        patch.object(trip_recovery.event_bus, "client", fake_redis),
    ):
        count = await trip_recovery.reconcile_stale_workflows()
        assert count == 3
        # Cancelled trip only transitions to CANCELLED (not PLANNING); exhausted trip transitions to PARTIAL
        statuses = [call.kwargs.get("new_status") for call in mock_trans.call_args_list]
        assert "CANCELLED" in statuses
        assert "PARTIAL" in statuses
        reclaimed = await trip_recovery.recover_pending_stream_entries()
        assert reclaimed == len(trip_recovery.STREAMS_AND_GROUPS)


@pytest.mark.asyncio
async def test_dlq_replay_eligibility_and_max_replay_cap():
    cap_msg = {
        "original_stream": "stream:travel:planning:initiated",
        "event": json.dumps(
            {
                "specversion": "1.0",
                "id": "evt_cap",
                "source": "/services/bff",
                "type": "com.travelbrain.trip.planning_initiated.v1",
                "subject": "cor_cap",
                "data": {
                    "tenant_id": "tenant_a",
                    "trip_id": "trip_cap",
                    "correlation_id": "cor_cap",
                    "_dlq_replay": {"replay_count": 3},
                },
            }
        ),
    }
    eligible_msg = {
        "original_stream": "stream:travel:planning:initiated",
        "event": json.dumps(
            {
                "specversion": "1.0",
                "id": "evt_ok",
                "source": "/services/bff",
                "type": "com.travelbrain.trip.planning_initiated.v1",
                "subject": "cor_ok",
                "data": {
                    "tenant_id": "tenant_a",
                    "trip_id": "trip_ok",
                    "correlation_id": "cor_ok",
                    "_dlq_replay": {"replay_count": 1},
                },
            }
        ),
    }
    mock_redis = MagicMock()
    mock_redis.ping = AsyncMock(return_value=True)
    mock_redis.xrange = AsyncMock(
        return_value=[("1-0", cap_msg), ("2-0", eligible_msg)]
    )
    mock_redis.xadd = AsyncMock(return_value="3-0")
    mock_redis.xdel = AsyncMock(return_value=1)
    mock_redis.close = AsyncMock()
    with (
        patch.object(dlq_replay.aioredis, "from_url", return_value=mock_redis),
        patch.object(
            dlq_replay,
            "get_trip_by_id",
            AsyncMock(
                return_value={
                    "trip_id": "trip_ok",
                    "status": "PLANNING",
                    "active_correlation_id": "cor_ok",
                    "deleted_at": None,
                }
            ),
        ),
        patch.object(
            dlq_replay,
            "db_get_workflow_attempt",
            AsyncMock(
                return_value={
                    "attempt_id": "att_ok",
                    "trip_id": "trip_ok",
                    "status": "RUNNING",
                }
            ),
        ),
        patch.object(dlq_replay, "record_trip_event", AsyncMock()) as mock_rec,
    ):
        replayed = await dlq_replay.replay_dlq(tenant_id="tenant_a", max_replays=3)
        assert replayed == 1
        mock_rec.assert_awaited_once()
        # First xadd goes to DLQ_TERMINAL_STREAM for capped msg, second goes to original stream
        streams_written = [call.args[0] for call in mock_redis.xadd.call_args_list]
        assert dlq_replay.DLQ_TERMINAL_STREAM in streams_written
        assert "stream:travel:planning:initiated" in streams_written
