"""Stale Workflow Reconciler & Consumer Pending-Entry Recovery Worker (Gap G / Section 6.7).
Scans for stale QUEUED/RUNNING workflow attempts, reconciles DB execution state
against Redis scatter-gather barriers, recovers pending consumer stream entries via XAUTOCLAIM,
and transitions timed-out attempts to FAILED or PARTIAL.
"""

import asyncio
import json
import logging
import os
import signal
import uuid
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from services.common.db import (
    db_health_check,
    get_admin_conn,
    init_db_pool,
    transition_trip,
)
from services.common.event_bus import EventBus
from services.common.telemetry import configure_structured_logging, setup_telemetry
from services.core.config import get_settings

configure_structured_logging()
logger = logging.getLogger("travelbrain.trip_store_recovery")
REDIS_URL = get_settings().redis.url
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-recovery"
setup_telemetry(service_name="trip-store-recovery")
event_bus = EventBus(redis_url=REDIS_URL)
stop_event = asyncio.Event()
STREAMS_AND_GROUPS = [
    ("stream:travel:planning:initiated", "cg-synthesis-init"),
    ("stream:travel:planning:initiated", "cg-flight-service"),
    ("stream:travel:planning:initiated", "cg-hotel-service"),
    ("stream:travel:planning:initiated", "cg-weather-service"),
    ("stream:travel:planning:initiated", "cg-destination-service"),
    ("stream:travel:planning:initiated", "cg-activities-service"),
    ("stream:travel:planning:initiated", "cg-transport-service"),
    ("stream:travel:planning:initiated", "cg-requirements-service"),
    ("stream:travel:flights:completed", "cg-synthesis-service"),
    ("stream:travel:hotels:completed", "cg-synthesis-service"),
    ("stream:travel:weather:completed", "cg-synthesis-service"),
    ("stream:travel:destinations:completed", "cg-synthesis-service"),
    ("stream:travel:activities:completed", "cg-synthesis-service"),
    ("stream:travel:transport:completed", "cg-synthesis-service"),
    ("stream:travel:requirements:completed", "cg-synthesis-service"),
    ("stream:travel:synthesis:completed", "cg-trip-store"),
]


async def check_cancellation_fence(trip_id: str, tenant_id: str) -> bool:
    """Checks whether a trip or workflow execution has been fenced by cancellation (Section 13.4)."""
    if event_bus.client:
        try:
            status = await event_bus.client.hget(
                f"tenant:{tenant_id}:barrier:{trip_id}", "status"
            )
            if status == "CANCELLED":
                return True
        except Exception:  # noqa: BLE001, S110
            pass
    return False


async def reconcile_stale_workflows() -> int:
    """Scans PostgreSQL trip_workflow_attempts for RUNNING or QUEUED attempts
    where last_heartbeat_at / started_at is older than stale_workflow_seconds (default 60s)
    or deadline_at < NOW().
    Reconciles execution state against Redis scatter-gather barriers and PostgreSQL domain states,
    re-dispatching eligible missing/failed domains or synthesis within bounded retry budgets,
    or transitioning exhausted workflows to FAILED / PARTIAL (Section 6.7).
    """
    reconciled_count = 0
    pool = await init_db_pool(service_name="trip_store")
    if pool is None:
        return 0
    settings = get_settings().workflow
    stale_threshold_seconds = settings.stale_workflow_seconds
    # 1. Query stale attempts using admin pool to scan across all tenants
    async with get_admin_conn(service_name="trip_store") as admin_conn:
        if not admin_conn:
            return 0
        async with admin_conn.cursor() as cur:
            await cur.execute(
                """
                SELECT a.attempt_id, a.tenant_id, a.trip_id, a.correlation_id, a.idempotency_key,
                       a.status, a.requested_domains, a.domain_states, a.attempt_number,
                       a.created_by, t.status AS trip_status, t.active_correlation_id, t.user_query, t.lock_version
                FROM trip_workflow_attempts a
                JOIN trips t ON (t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id)
                WHERE a.status IN ('QUEUED', 'RUNNING')
                  AND (a.deadline_at < NOW() OR COALESCE(a.last_heartbeat_at, a.started_at, a.created_at) < NOW() - (%s * INTERVAL '1 second'))
                  AND t.deleted_at IS NULL
                FOR UPDATE OF a SKIP LOCKED;
                """,
                (int(stale_threshold_seconds),),
            )
            rows = await cur.fetchall()
            for row in rows:
                (
                    attempt_id,
                    tenant_id,
                    trip_id,
                    correlation_id,
                    idem_key,
                    _attempt_status,
                    raw_requested,
                    raw_domain_states,
                    attempt_num,
                    created_by,
                    trip_status,
                    active_cid,
                    user_query,
                    lock_version,
                ) = row
                logger.warning(
                    f"Reconciler evaluating stale attempt '{attempt_id}' for trip '{trip_id}' (correlation: '{correlation_id}')"
                )
                # Check active execution fence
                if trip_status != "CANCELLED" and (
                    active_cid != correlation_id
                    or trip_status not in ("PLANNING", "EDITING")
                ):
                    logger.info(
                        f"Attempt '{attempt_id}' is no longer active for trip '{trip_id}' (active: '{active_cid}'); marking STALE."
                    )
                    await cur.execute(
                        "UPDATE trip_workflow_attempts SET status = 'STALE', updated_at = NOW() WHERE attempt_id = %s;",
                        (attempt_id,),
                    )
                    reconciled_count += 1
                    continue
                # Check if trip or Redis barrier is CANCELLED
                is_cancelled = trip_status == "CANCELLED"
                if not is_cancelled and event_bus.client:
                    b_status = await event_bus.client.hget(
                        f"tenant:{tenant_id}:barrier:{correlation_id}", "status"
                    )
                    if b_status == "CANCELLED":
                        is_cancelled = True
                if is_cancelled:
                    logger.info(
                        f"Attempt '{attempt_id}' or trip '{trip_id}' is CANCELLED; marking attempt CANCELLED."
                    )
                    await cur.execute(
                        "UPDATE trip_workflow_attempts SET status = 'CANCELLED', cancelled_at = NOW(), updated_at = NOW() WHERE attempt_id = %s;",
                        (attempt_id,),
                    )
                    await cur.execute("SELECT set_tenant_context(%s);", (tenant_id,))
                    t_conn = admin_conn
                    if t_conn:
                        try:
                            await transition_trip(
                                tenant_id=tenant_id,
                                trip_id=trip_id,
                                expected_status=["PLANNING", "EDITING", "DRAFT"],
                                new_status="CANCELLED",
                                actor_user_id=created_by,
                                correlation_id=correlation_id,
                                conn=t_conn,
                            )
                        except (
                            RuntimeError,
                            ValueError,
                            KeyError,
                            TypeError,
                            OSError,
                            AttributeError,
                        ) as exc:
                            logger.debug(f"Transition to CANCELLED skipped: {exc}")
                    reconciled_count += 1
                    continue
                # Parse domain states and requested domains
                if isinstance(raw_requested, list):
                    requested = raw_requested
                elif isinstance(raw_requested, str):
                    try:
                        requested = json.loads(raw_requested)
                    except (json.JSONDecodeError, TypeError):
                        requested = ["flight", "hotel", "weather", "synthesis"]
                else:
                    requested = ["flight", "hotel", "weather", "synthesis"]
                if isinstance(raw_domain_states, dict):
                    domain_states = raw_domain_states
                elif isinstance(raw_domain_states, str):
                    try:
                        domain_states = json.loads(raw_domain_states)
                    except (json.JSONDecodeError, TypeError):
                        domain_states = {}
                else:
                    domain_states = {}
                # Check Redis barrier state for agent results
                barrier_data: dict[str, Any] = {}
                if event_bus.client:
                    barrier_data = await event_bus.client.hgetall(
                        f"tenant:{tenant_id}:barrier:{correlation_id}"
                    )
                # Determine completion of each domain
                agent_domains = [d for d in requested if d != "synthesis"]
                missing_or_failed = []
                eligible_for_retry = []
                for requested_domain in agent_domains:
                    domain = settings.normalize_domain(requested_domain)
                    d_state = domain_states.get(domain, {})
                    d_status = (
                        d_state.get("status") if isinstance(d_state, dict) else None
                    )
                    d_attempts = (
                        d_state.get("attempt_count", 0)
                        if isinstance(d_state, dict)
                        else 0
                    )
                    has_barrier_res = f"{domain}_results" in barrier_data
                    if d_status == "COMPLETED" or has_barrier_res:
                        domain_states[domain] = {
                            "status": "COMPLETED",
                            "attempt_count": max(d_attempts, 1),
                            "completed_at": (
                                d_state.get("completed_at")
                                if isinstance(d_state, dict)
                                else None
                            )
                            or datetime.now(UTC).isoformat(),
                        }
                    else:
                        missing_or_failed.append(domain)
                        if d_attempts < settings.max_attempts_for(domain):
                            eligible_for_retry.append(domain)
                # Execute tenant-scoped recovery logic
                await cur.execute("SELECT set_tenant_context(%s);", (tenant_id,))
                t_conn = admin_conn
                if not t_conn:
                    continue
                # Case A: Missing/failed domains exist and retry logic shares the admin transaction
                if eligible_for_retry:
                    new_attempt_num = attempt_num + 1
                    logger.info(
                        f"Reconciler re-dispatching domains {eligible_for_retry} for trip '{trip_id}' (attempt {new_attempt_num})"
                    )
                    for domain in eligible_for_retry:
                        curr_cnt = (
                            domain_states.get(domain, {}).get("attempt_count", 0)
                            if isinstance(domain_states.get(domain), dict)
                            else 0
                        )
                        domain_states[domain] = {
                            "status": "QUEUED",
                            "attempt_count": curr_cnt + 1,
                            "started_at": datetime.now(UTC).isoformat(),
                            "last_error_code": "STALE_RECOVERY_RETRY",
                            "retryable": True,
                        }
                    # Update attempt row
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET domain_states = %s::jsonb,
                            attempt_number = %s,
                            last_heartbeat_at = NOW(),
                            updated_at = NOW()
                        WHERE attempt_id = %s;
                        """,
                        (json.dumps(domain_states), new_attempt_num, attempt_id),
                    )
                    # Construct & dispatch recovery event
                    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload_dict = {
                        "trip_id": trip_id,
                        "correlation_id": correlation_id,
                        "user_id": created_by,
                        "tenant_id": tenant_id,
                        "user_query": user_query or "",
                        "workflow_mode": "full",
                        "idempotency_key": idem_key,
                        "planning_attempt_count": new_attempt_num,
                        "expected_version_number": lock_version,
                        "attempt_id": attempt_id,
                        "requested_domains": eligible_for_retry,
                        "preserve_user_edits": True,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/trip-store-recovery",
                        "type": "com.travelbrain.trip.planning_initiated.v1",
                        "subject": correlation_id,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    # Record event & write to outbox
                    async with t_conn.cursor() as t_cur:
                        await t_cur.execute(
                            """
                            INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                            VALUES (%s, %s, %s, %s, %s::jsonb);
                            """,
                            (
                                evt_id,
                                tenant_id,
                                correlation_id,
                                "com.travelbrain.trip.workflow.recovery_redispatched.v1",
                                json.dumps(payload_dict),
                            ),
                        )
                        await t_cur.execute(
                            """
                            INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                            VALUES (%s, %s, %s, %s, %s::jsonb);
                            """,
                            (
                                tenant_id,
                                correlation_id,
                                "stream:travel:planning:initiated",
                                "com.travelbrain.trip.planning_initiated.v1",
                                json.dumps(ce_payload),
                            ),
                        )
                    reconciled_count += 1
                    continue
                # Case B: All agent domains completed, synthesis is pending/stale
                synth_state = (
                    domain_states.get("synthesis", {}).get("status")
                    if isinstance(domain_states.get("synthesis"), dict)
                    else None
                )
                if not missing_or_failed and synth_state != "COMPLETED":
                    logger.info(
                        f"Reconciler triggering synthesis for trip '{trip_id}' (correlation: '{correlation_id}')"
                    )
                    from services.synthesis_service.barrier import (
                        BarrierStateMachine,
                    )

                    barrier_sm = BarrierStateMachine(event_bus.client)
                    await barrier_sm.try_claim_synthesis(
                        correlation_id, force_partial=True, tenant_id=tenant_id
                    )
                    curr_synth_cnt = (
                        domain_states.get("synthesis", {}).get("attempt_count", 0)
                        if isinstance(domain_states.get("synthesis"), dict)
                        else 0
                    )
                    domain_states["synthesis"] = {
                        "status": "RUNNING",
                        "attempt_count": curr_synth_cnt + 1,
                        "started_at": datetime.now(UTC).isoformat(),
                    }
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET domain_states = %s::jsonb,
                            last_heartbeat_at = NOW(),
                            updated_at = NOW()
                        WHERE attempt_id = %s;
                        """,
                        (json.dumps(domain_states), attempt_id),
                    )
                    reconciled_count += 1
                    continue
                # Case C: Retry budget exhausted for failed domains
                if missing_or_failed and not eligible_for_retry:
                    has_any_results = any(
                        f"{d}_results" in barrier_data for d in agent_domains
                    )
                    final_status = "PARTIAL" if has_any_results else "FAILED"
                    logger.warning(
                        f"Reconciler marking trip '{trip_id}' as {final_status} (retry budget exhausted for {missing_or_failed})"
                    )
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET status = %s,
                            error_code = 'RETRY_BUDGET_EXHAUSTED',
                            error_message = %s,
                            completed_at = NOW(),
                            updated_at = NOW()
                        WHERE attempt_id = %s;
                        """,
                        (
                            final_status,
                            f"Retry budget exhausted for domains: {', '.join(missing_or_failed)}",
                            attempt_id,
                        ),
                    )
                    async with t_conn.cursor() as t_cur:
                        try:
                            await transition_trip(
                                tenant_id=tenant_id,
                                trip_id=trip_id,
                                expected_status=["PLANNING", "EDITING"],
                                new_status=final_status,
                                actor_user_id=created_by,
                                correlation_id=correlation_id,
                                error_code="RETRY_BUDGET_EXHAUSTED",
                                error_message=f"Retry budget exhausted for domains: {', '.join(missing_or_failed)}",
                                conn=t_conn,
                            )
                        except (
                            RuntimeError,
                            ValueError,
                            KeyError,
                            TypeError,
                            OSError,
                            AttributeError,
                        ) as exc:
                            logger.debug(
                                f"Transition to {final_status} during recovery skipped: {exc}"
                            )
                    reconciled_count += 1
    return reconciled_count


async def recover_pending_stream_entries() -> int:
    """Consumer pending-entry recovery using XPENDING / XAUTOCLAIM across all worker streams & groups (Gap G / Section 6.8).
    Reclaims stuck messages in consumer groups that were not acknowledged after worker pod crash.
    """
    if not event_bus.client:
        return 0
    reclaimed_total = 0
    for stream_name, group_name in STREAMS_AND_GROUPS:
        try:
            pending = await event_bus.client.xpending(stream_name, group_name)
            if pending and pending.get("pending", 0) > 0:
                autoclaim_res = await event_bus.client.xautoclaim(
                    stream_name,
                    group_name,
                    f"recovery-{HOSTNAME}",
                    min_idle_time=60000,
                    start_id="0-0",
                    count=10,
                )
                if autoclaim_res and len(autoclaim_res) >= 2:
                    reclaimed_msgs = autoclaim_res[1]
                    reclaimed_total += len(reclaimed_msgs)
                    if reclaimed_msgs:
                        logger.info(
                            f"XAUTOCLAIM reclaimed {len(reclaimed_msgs)} pending messages on '{stream_name}' group '{group_name}'"
                        )
        except (
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            AttributeError,
        ) as exc:
            logger.debug(f"XAUTOCLAIM scan on {stream_name}/{group_name}: {exc}")
    return reclaimed_total


async def recovery_loop() -> None:
    logger.info("Stale workflow reconciler & consumer recovery loop started.")
    while not stop_event.is_set():
        try:
            stale_rec = await reconcile_stale_workflows()
            if stale_rec > 0:
                logger.info(f"Reconciled {stale_rec} stale workflows.")
            stream_rec = await recover_pending_stream_entries()
            if stream_rec > 0:
                logger.info(f"Reclaimed {stream_rec} pending stream messages.")
        except (
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            AttributeError,
        ) as exc:
            logger.error(f"Error in recovery loop: {exc}")
        await asyncio.sleep(15.0)


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "trip-store-recovery"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="trip_store")
    redis_ok = await event_bus.health_check()
    env = get_settings().app.environment.lower()
    if db_ok and redis_ok and not stop_event.is_set():
        return web.json_response(
            {"status": "READY", "database": "connected", "redis": "connected"}
        )
    if env in ("production", "staging"):
        return web.json_response(
            {"status": "UNHEALTHY", "database": db_ok, "redis": redis_ok}, status=503
        )
    return web.json_response({"status": "UNHEALTHY"}, status=503)


async def main() -> None:
    await event_bus.connect()
    loop = asyncio.get_running_loop()

    def handle_shutdown() -> None:
        logger.info("SIGTERM/SIGINT received. Shutting down recovery worker...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_shutdown)
        except NotImplementedError:
            pass
    app = web.Application()
    app.router.add_get("/health/live", handle_liveness)
    app.router.add_get("/health/ready", handle_readiness)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", 8089)
    await site.start()
    rec_task = asyncio.create_task(recovery_loop())
    try:
        while not stop_event.is_set():
            await asyncio.sleep(1.0)
    finally:
        rec_task.cancel()
        await event_bus.close()
        logger.info("Trip store recovery worker stopped.")


if __name__ == "__main__":
    asyncio.run(main())
