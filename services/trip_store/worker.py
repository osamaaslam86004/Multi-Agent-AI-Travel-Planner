"""Trip Store Persistence Worker subscribing to synthesis completion events
and maintaining read models and audit logs.
"""

import asyncio
import logging
import os
import signal
from typing import Any

from aiohttp import web

from services.common.db import (
    db_health_check,
    db_is_event_processed,
    db_is_workflow_cancelled,
    db_is_workflow_current,
    db_mark_event_processed,
    init_db_pool,
    upsert_trip_result,
)
from services.common.event_bus import EventBus
from services.common.schemas import CloudEvent
from services.common.telemetry import (
    configure_structured_logging,
    set_log_context,
    setup_telemetry,
    traced_event_handler,
)
from services.contracts.streams import SYNTHESIS_COMPLETED
from services.core.config import get_settings

configure_structured_logging()
logger = logging.getLogger("travelbrain.trip_store_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = SYNTHESIS_COMPLETED
CONSUMER_GROUP = "cg-trip-store"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"trip-store-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="trip-store-service")
event_bus = EventBus(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "trip-store-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="trip_store")
    redis_ok = await event_bus.health_check()
    env = get_settings().app.environment.lower()
    if (not db_ok or not redis_ok) and env in ("production", "staging"):
        return web.json_response(
            {
                "status": "UNHEALTHY",
                "database": "connected" if db_ok else "unavailable",
                "redis": "connected" if redis_ok else "unavailable",
            },
            status=503,
        )
    if is_healthy and not stop_event.is_set():
        return web.json_response(
            {
                "status": "READY",
                "database": "connected" if db_ok else "degraded",
                "redis": "connected" if redis_ok else "degraded",
            }
        )
    return web.json_response({"status": "DRAINING"}, status=503)


async def start_health_server() -> None:
    app = web.Application()
    app.router.add_get("/health/live", handle_liveness)
    app.router.add_get("/health/ready", handle_readiness)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", 8080)
    await site.start()
    logger.info("Trip store worker health probe server listening on port 8080")


@traced_event_handler("ai.persistence.trip_store")
async def handle_synthesis_completed(event: CloudEvent[Any]) -> None:
    data = event.data if isinstance(event.data, dict) else event.data.model_dump()
    cid = data.get("correlation_id") or event.subject
    if not cid:
        logger.warning("Synthesis completed event missing correlation_id/subject; dropping.")
        return
    user_id = data.get("user_id", "guest")
    raw_tenant = data.get("tenant_id")
    if not raw_tenant or not str(raw_tenant).strip():
        raise ValueError("Synthesis completion is missing authenticated tenant_id")
    tenant_id = str(raw_tenant).strip()
    raw_trip_id = data.get("trip_id")
    if not raw_trip_id or not str(raw_trip_id).strip():
        raise ValueError("Synthesis completion is missing durable trip_id")
    trip_id: str = str(raw_trip_id).strip()
    set_log_context(correlation_id=cid, tenant_id=tenant_id)
    # Gap H: Idempotency check
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        logger.info(
            f"Duplicate event '{event.id}' already processed by group '{CONSUMER_GROUP}'; skipping."
        )
        return
    # Section 6.6: Persistence fencing check
    if await db_is_workflow_cancelled(tenant_id, cid):
        logger.warning(f"Workflow '{cid}' is cancelled; ignoring stale synthesis completion.")
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    if not await db_is_workflow_current(tenant_id, trip_id, cid):
        logger.warning(
            f"Workflow '{cid}' is no longer active correlation for trip '{trip_id}'; ignoring superseded synthesis completion."
        )
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    user_query = data.get("user_query", "")
    flight_results = data.get("flight_results", "")
    hotel_results = data.get("hotel_results", "")
    weather_results = data.get("weather_results", "")
    destination_results = data.get("destination_results", "")
    activities_results = data.get("activities_results", "")
    transport_results = data.get("transport_results", "")
    requirements_results = data.get("requirements_results", "")
    itinerary = data.get("itinerary", "")
    final_response = data.get("final_response", "")
    flight_degraded = data.get("flight_degraded", False)
    hotel_degraded = data.get("hotel_degraded", False)
    weather_degraded = data.get("weather_degraded", False)
    dest_degraded = data.get("destination_degraded", False)
    act_degraded = data.get("activities_degraded", False)
    trans_degraded = data.get("transport_degraded", False)
    req_degraded = data.get("requirements_degraded", False)
    mode = data.get("mode", "full")
    target_day = data.get("target_day")
    target_section = data.get("target_section")
    preserve_user_edits = data.get("preserve_user_edits", True)
    logger.info(f"Trip store worker persisting completed trip '{cid}'")
    expected_version_number = data.get("expected_version_number")
    itinerary_items = data.get("itinerary_items") or []
    budget_entries = data.get("budget_entries") or []
    await upsert_trip_result(
        tenant_id=tenant_id,
        user_id=user_id,
        correlation_id=cid,
        user_query=user_query,
        flight_results=flight_results,
        hotel_results=hotel_results,
        weather_results=weather_results,
        destination_results=destination_results,
        activities_results=activities_results,
        transport_results=transport_results,
        requirements_results=requirements_results,
        itinerary=itinerary,
        final_response=final_response,
        flight_degraded=flight_degraded,
        hotel_degraded=hotel_degraded,
        weather_degraded=weather_degraded,
        destination_degraded=dest_degraded,
        activities_degraded=act_degraded,
        transport_degraded=trans_degraded,
        requirements_degraded=req_degraded,
        mode=mode,
        target_day=target_day,
        target_section=target_section,
        preserve_user_edits=preserve_user_edits,
        expected_version_number=expected_version_number,
        gen_items=itinerary_items,
        gen_budgets=budget_entries,
        provider_results_metadata=data.get("provider_results_metadata") or {},
        attempt_id=data.get("attempt_id"),
    )
    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def main() -> None:
    await init_db_pool(service_name="trip_store")
    await event_bus.connect()
    loop = asyncio.get_running_loop()

    def handle_shutdown() -> None:
        logger.info("SIGTERM/SIGINT received. Initiating graceful shutdown drain...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_shutdown)
        except NotImplementedError:
            pass
    asyncio.create_task(start_health_server())
    try:
        await event_bus.consume(
            STREAM_IN,
            CONSUMER_GROUP,
            CONSUMER_NAME,
            handle_synthesis_completed,
            stop_event=stop_event,
        )
    finally:
        await event_bus.close()
        logger.info("Trip store worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
