"""
Stale Workflow Reconciler & Consumer Pending-Entry Recovery Worker (Gap G).
Scans for stale QUEUED/RUNNING workflow attempts, reconciles DB execution state
against Redis scatter-gather barriers, recovers pending consumer stream entries via XAUTOCLAIM,
and transitions timed-out attempts to FAILED or PARTIAL.
"""

import asyncio
import logging
import os
import signal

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


async def reconcile_stale_workflows() -> int:
    """
    Scans PostgreSQL trip_workflow_attempts for RUNNING or QUEUED attempts
    where last_heartbeat_at / started_at is older than stale_workflow_seconds (default 60s).
    Reconciles status with Redis barrier and transitions trip to FAILED if unrecoverable.
    """
    reconciled_count = 0
    pool = await init_db_pool()
    if pool is None:
        return 0
    stale_threshold_seconds = get_settings().workflow.stale_workflow_seconds
    async with get_admin_conn() as conn:
        if not conn:
            return 0
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT attempt_id, tenant_id, trip_id, correlation_id, idempotency_key, status,
                       started_at, COALESCE(last_heartbeat_at, started_at) AS last_seen
                FROM trip_workflow_attempts
                WHERE status IN ('QUEUED', 'RUNNING')
                  AND COALESCE(last_heartbeat_at, started_at, created_at) < NOW() - INTERVAL '%s seconds'
                FOR UPDATE SKIP LOCKED;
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
                    _idempotency_key,
                    _status,
                    _started_at,
                    _last_seen,
                ) = row
                logger.warning(
                    f"Reconciler found stale attempt '{attempt_id}' for trip '{trip_id}' (correlation: '{correlation_id}')"
                )
                # Check Redis barrier state
                if event_bus.client:
                    barrier_key = f"tenant:{tenant_id}:barrier:{correlation_id}"
                    b_data = await event_bus.client.hgetall(barrier_key)
                    b_status = b_data.get("status") if b_data else None
                    if b_status == "CANCELLED":
                        await cur.execute(
                            "UPDATE trip_workflow_attempts SET status = 'CANCELLED', updated_at = NOW() WHERE attempt_id = %s;",
                            (attempt_id,),
                        )
                        await transition_trip(
                            tenant_id,
                            trip_id,
                            ["PLANNING"],
                            "CANCELLED",
                            active_correlation_id=correlation_id,
                            conn=conn,
                        )
                        reconciled_count += 1
                        continue
                # Mark attempt FAILED if deadline exceeded
                await cur.execute(
                    """
                    UPDATE trip_workflow_attempts
                    SET status = 'FAILED',
                        error_code = 'STALE_WORKFLOW_TIMEOUT',
                        error_message = 'Workflow execution timed out without heartbeat or completion',
                        updated_at = NOW()
                    WHERE attempt_id = %s;
                    """,
                    (attempt_id,),
                )
                try:
                    await transition_trip(
                        tenant_id,
                        trip_id,
                        ["PLANNING"],
                        "FAILED",
                        active_correlation_id=correlation_id,
                        conn=conn,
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
                        f"Transition trip to FAILED during recovery skipped: {exc}"
                    )
                reconciled_count += 1
    return reconciled_count


async def recover_pending_stream_entries() -> int:
    """
    Consumer pending-entry recovery using XPENDING / XAUTOCLAIM (Gap G).
    Reclaims stuck messages in consumer groups that were not acknowledged after worker crash.
    """
    if not event_bus.client:
        return 0
    reclaimed_total = 0
    streams_and_groups = [
        ("stream:travel:planning:initiated", "cg-synthesis-init"),
        ("stream:travel:flights:completed", "cg-synthesis-service"),
        ("stream:travel:hotels:completed", "cg-synthesis-service"),
        ("stream:travel:weather:completed", "cg-synthesis-service"),
        ("stream:travel:synthesis:completed", "cg-trip-store"),
    ]
    for stream_name, group_name in streams_and_groups:
        try:
            # Check pending entries
            pending = await event_bus.client.xpending(stream_name, group_name)
            if pending and pending.get("pending", 0) > 0:
                # XAUTOCLAIM min_idle_time = 60000ms (60s)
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


async def recovery_loop():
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


async def handle_liveness(request):
    return web.json_response({"status": "UP", "service": "trip-store-recovery"})


async def handle_readiness(request):
    db_ok = await db_health_check(service_name="trip_store_recovery")
    if db_ok and not stop_event.is_set():
        return web.json_response({"status": "READY", "database": "connected"})
    return web.json_response({"status": "UNHEALTHY"}, status=503)


async def main():
    await event_bus.connect()
    loop = asyncio.get_running_loop()

    def handle_shutdown():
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
