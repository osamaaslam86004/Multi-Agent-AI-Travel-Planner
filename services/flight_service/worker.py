"""Flight Agent background worker subscribing to Redis Streams with OpenTelemetry tracing,
Structured Logging, Signal-based Graceful Shutdown, and HTTP Health Probes.
"""

import asyncio
import logging
import os
import signal

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
from aiohttp import web

try:
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )
except ImportError:
    TraceContextTextMapPropagator = None
from services.common.db import (
    db_health_check,
    db_is_event_processed,
    db_is_workflow_cancelled,
    db_is_workflow_current,
    db_mark_event_processed,
    db_update_domain_attempt_state,
    init_db_pool,
)
from services.common.event_bus import EventBus
from services.common.schemas import (
    CloudEvent,
    FlightResultPayload,
    PlanningInitiatedPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    extract_otel_context,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.core.config import get_settings
from services.flight_service.provider import FlightProvider

configure_structured_logging()
logger = logging.getLogger("travelbrain.flight_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = "stream:travel:planning:initiated"
STREAM_OUT = "stream:travel:flights:completed"
CONSUMER_GROUP = "cg-flight-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"flight-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="flight-service")
tracer = get_tracer("travelbrain.flight_worker")
event_bus = EventBus(redis_url=REDIS_URL)
provider = FlightProvider(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "flight-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="flight_service")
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
    logger.info("Flight worker health probe server listening on port 8080")


async def handle_planning_initiated(
    event: CloudEvent[PlanningInitiatedPayload],
) -> None:
    data = event.data
    correlation_id = (
        data.get("correlation_id") if isinstance(data, dict) else data.correlation_id
    )
    tenant_id = (
        data.get("tenant_id")
        if isinstance(data, dict)
        else getattr(data, "tenant_id", None)
    )
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("Planning event is missing authenticated tenant_id")
    tenant_id = str(tenant_id).strip()
    user_id = (
        data.get("user_id", "unknown")
        if isinstance(data, dict)
        else getattr(data, "user_id", "unknown")
    )
    trip_id = (
        data.get("trip_id")
        if isinstance(data, dict)
        else getattr(data, "trip_id", correlation_id)
    ) or correlation_id
    set_log_context(correlation_id=correlation_id, tenant_id=tenant_id)
    # Gap H: Idempotency check
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        logger.info(
            f"Duplicate event '{event.id}' already processed by group '{CONSUMER_GROUP}'; skipping."
        )
        return
    # Section 6.6: Fencing check before work
    if await db_is_workflow_cancelled(tenant_id, correlation_id):
        logger.warning(
            f"Workflow {correlation_id} is cancelled in DB; aborting execution."
        )
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
        logger.warning(
            f"Workflow {correlation_id} is no longer current for trip {trip_id}; aborting execution."
        )
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    if event_bus.client:
        b_status = await event_bus.client.hget(
            f"tenant:{tenant_id}:barrier:{correlation_id}", "status"
        )
        if b_status == "CANCELLED":
            logger.warning(
                f"Workflow {correlation_id} cancelled in Redis; aborting execution."
            )
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
            return
    query = data.get("user_query") if isinstance(data, dict) else data.user_query
    destination = (
        data.get("destination")
        if isinstance(data, dict)
        else getattr(data, "destination", None)
    )
    departure_city = (
        data.get("departure_city")
        if isinstance(data, dict)
        else getattr(data, "departure_city", None)
    )
    dates = (
        data.get("dates") if isinstance(data, dict) else getattr(data, "dates", None)
    )
    logger.info(
        f"Processing flight search for trip {correlation_id} (query: '{query}', dep: '{departure_city}', dest: '{destination}')"
    )
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="flight",
        status="RUNNING",
    )
    carrier = {"traceparent": event.traceparent} if event.traceparent else {}
    otel_ctx = extract_otel_context(carrier)
    domain_timeout = get_settings().workflow.domain_timeout_seconds
    with tracer.start_as_current_span("flight_worker.search", context=otel_ctx):
        await event_bus.publish_progress(
            correlation_id,
            {
                "stage": "flights_in_progress",
                "message": "Flight Agent is analyzing routes, airlines, and schedule options...",
                "percentage": 25,
            },
            tenant_id=tenant_id,
        )
        try:
            async with asyncio.timeout(domain_timeout):
                provider_res = await provider.search_flights(
                    query=query,
                    departure_city=departure_city,
                    destination=destination,
                    dates=dates,
                    tenant_id=tenant_id,
                )
            out_event = CloudEvent[FlightResultPayload](
                id=f"{event.id or correlation_id}:flight",
                source="/services/flight-agent",
                type="com.travelbrain.flights.completed.v1",
                subject=correlation_id,
                traceparent=event.traceparent,
                data=FlightResultPayload(
                    correlation_id=correlation_id,
                    trip_id=trip_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    user_query=query,
                    success=True,
                    results=provider_res.text,
                    source=provider_res.source,
                    degraded=provider_res.degraded,
                    cached=False,
                ),
            )
            # Section 6.6: Execution fencing before publish
            if await db_is_workflow_cancelled(tenant_id, correlation_id):
                logger.warning(
                    f"Workflow {correlation_id} cancelled before publish; dropping result."
                )
                if event.id:
                    await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
                return
            if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
                logger.warning(
                    f"Workflow {correlation_id} no longer current before publish; dropping result."
                )
                if event.id:
                    await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
                return
            if event_bus.client:
                b_status = await event_bus.client.hget(
                    f"tenant:{tenant_id}:barrier:{correlation_id}", "status"
                )
                if b_status == "CANCELLED":
                    logger.warning(
                        f"Workflow {correlation_id} cancelled before publish; dropping result."
                    )
                    if event.id:
                        await db_mark_event_processed(
                            tenant_id, event.id, CONSUMER_GROUP
                        )
                    return
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="flight",
                status="COMPLETED",
            )
            await event_bus.publish(STREAM_OUT, out_event)
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
            await event_bus.publish_progress(
                correlation_id,
                {
                    "stage": "flights_completed",
                    "message": "Flight recommendations compiled successfully.",
                    "percentage": 40,
                    "degraded": provider_res.degraded,
                },
                tenant_id=tenant_id,
            )
            logger.info(f"Published flight results for trip {correlation_id}")
        except (
            aioredis.RedisError,
            TimeoutError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            logger.error(f"Flight search failed for trip {correlation_id}: {exc}")
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="flight",
                status="FAILED",
                error_code="PROVIDER_ERROR",
            )
            out_event = CloudEvent[FlightResultPayload](
                id=f"{event.id or correlation_id}:flight",
                source="/services/flight-agent",
                type="com.travelbrain.flights.completed.v1",
                subject=correlation_id,
                traceparent=event.traceparent,
                data=FlightResultPayload(
                    correlation_id=correlation_id,
                    trip_id=trip_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    success=False,
                    results="Flight information currently unavailable.",
                    source="error",
                    degraded=True,
                    error=str(exc),
                ),
            )
            await event_bus.publish(STREAM_OUT, out_event)
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def main() -> None:
    await init_db_pool(service_name="flight_service")
    await event_bus.connect()
    loop = asyncio.get_running_loop()

    def handle_shutdown() -> None:
        logger.info("SIGTERM/SIGINT received. Initiating flight worker drain...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_shutdown)
        except NotImplementedError:
            pass
    asyncio.create_task(start_health_server())
    try:
        await event_bus.consume(
            stream_name=STREAM_IN,
            group_name=CONSUMER_GROUP,
            consumer_name=CONSUMER_NAME,
            handler=handle_planning_initiated,
            stop_event=stop_event,
        )
    finally:
        await provider.close()
        await event_bus.close()
        logger.info("Flight worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
