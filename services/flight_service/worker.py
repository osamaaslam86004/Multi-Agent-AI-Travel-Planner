"""
Flight Agent Worker: Stream subscriber and workflow orchestrator for Flight queries (Phase 5.1).
Processes 'stream:travel:planning:initiated' events, queries FlightProvider with AviationStack MCP,
records provider provenance in PostgreSQL, and emits 'com.travelbrain.flights.completed.v1'.
"""

import asyncio
import hashlib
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
    db_update_domain_attempt_state,
    init_db_pool,
)
from services.common.event_bus import EventBus
from services.common.providers.contracts import ProviderContext
from services.common.schemas import CloudEvent, FlightResultPayload
from services.common.telemetry import (
    configure_structured_logging,
    extract_otel_context,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.contracts.streams import FLIGHTS_COMPLETED, PLANNING_INITIATED
from services.core.config import get_settings
from services.flight_service.provider import FlightProvider

setup_telemetry(service_name="flight-service")
configure_structured_logging(service_name="flight-service")
logger = logging.getLogger("travelbrain.flight_worker")
tracer = get_tracer("travelbrain.flight_worker")
STREAM_IN = PLANNING_INITIATED
STREAM_OUT = FLIGHTS_COMPLETED
CONSUMER_GROUP = "cg-flight-service"
CONSUMER_NAME = f"flight-worker-{os.getpid()}"
provider = FlightProvider()
event_bus = EventBus()
stop_event = asyncio.Event()


async def handle_health_check(request: web.Request) -> web.Response:
    r = await provider.get_redis()
    redis_ok = False
    if r:
        try:
            await r.ping()
            redis_ok = True
        except Exception:  # noqa: BLE001, S110
            pass
    db_ok = await db_health_check(service_name="flight_service")
    env = get_settings().app.environment.lower()
    if not db_ok and env in ("production", "staging"):
        return web.json_response(
            {
                "status": "UNHEALTHY",
                "redis": "connected" if redis_ok else "disconnected",
                "database": "unavailable",
            },
            status=533,
        )
    return web.json_response(
        {
            "status": "HEALTHY" if db_ok else "DEGRADED",
            "redis": "connected" if redis_ok else "disconnected",
            "database": "connected" if db_ok else "unavailable",
        }
    )


async def start_health_server() -> None:
    app = web.Application()

    async def handle_live_health(request: web.Request) -> web.StreamResponse:
        return web.json_response({"status": "UP"})

    app.router.add_get("/health/live", handle_live_health)
    app.router.add_get("/health/ready", handle_health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", 8081)
    await site.start()


async def handle_planning_initiated(
    event: CloudEvent[dict[str, Any]] | dict[str, Any],
) -> bool:
    if isinstance(event, dict):
        e_id = event.get("id", "evt_dict_fl")
        e_type = event.get("type", "com.travelbrain.trip.planning.initiated")
        e_tenant = event.get("tenant_id", "default")
        data = event.get("data", {})
        event = CloudEvent[dict[str, Any]](
            id=e_id, type=e_type, tenant_id=e_tenant, source="/tests", data=data
        )
    data = event.data
    correlation_id = (
        (
            data.get("correlation_id")
            if isinstance(data, dict)
            else getattr(data, "correlation_id", None)
        )
        or event.subject
        or "corr_fl"
    )
    trip_id = (
        data.get("trip_id")
        if isinstance(data, dict)
        else getattr(data, "trip_id", None)
    )
    tenant_id = (
        data.get("tenant_id")
        if isinstance(data, dict)
        else getattr(data, "tenant_id", "default")
    ) or "default"
    user_id = (
        data.get("user_id")
        if isinstance(data, dict)
        else getattr(data, "user_id", "unknown")
    ) or "unknown"
    set_log_context(
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        traceparent=event.traceparent,
    )
    requested_domains = (
        data.get("requested_domains")
        if isinstance(data, dict)
        else getattr(data, "requested_domains", None)
    )
    if requested_domains and "flight" not in requested_domains:
        logger.info(
            f"Flight domain not in requested_domains {requested_domains}; skipping event '{event.id}'."
        )
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return True
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        logger.info(
            f"Event {event.id} already processed by group {CONSUMER_GROUP}. Skipping."
        )
        return True
    if await db_is_workflow_cancelled(tenant_id, correlation_id):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return True
    if not await db_is_workflow_current(tenant_id, trip_id or "", correlation_id):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return True
    query = (
        data.get("user_query")
        if isinstance(data, dict)
        else getattr(data, "user_query", "")
    )
    departure_city = (
        data.get("departure_city")
        if isinstance(data, dict)
        else getattr(data, "departure_city", None)
    )
    destination = (
        data.get("destination")
        if isinstance(data, dict)
        else getattr(data, "destination", None)
    )
    dates = (
        data.get("dates") if isinstance(data, dict) else getattr(data, "dates", None)
    )
    logger.info(f"Processing flight search for trip {correlation_id}")
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="flight",
        status="RUNNING",
    )
    carrier = {"traceparent": event.traceparent} if event.traceparent else {}
    otel_ctx = extract_otel_context(carrier)
    domain_timeout = get_settings().workflow.timeout_for("flight")
    with tracer.start_as_current_span("flight_worker.search", context=otel_ctx):
        await event_bus.publish_progress(
            correlation_id,
            {"stage": "flights_in_progress", "percentage": 25},
            tenant_id=tenant_id,
        )
        try:
            async with asyncio.timeout(domain_timeout):
                attempt_id = (
                    data.get("attempt_id")
                    if isinstance(data, dict)
                    else getattr(data, "attempt_id", None)
                )
                provider_context = ProviderContext(
                    tenant_id=tenant_id,
                    trip_id=trip_id,
                    correlation_id=correlation_id,
                    attempt_id=attempt_id,
                    event_id=event.id,
                    user_id=user_id,
                    traceparent=event.traceparent,
                    deadline_seconds=domain_timeout,
                )
                provider_res = await provider.search_flights(
                    query=query or "flight",
                    departure_city=departure_city,
                    destination=destination,
                    dates=dates,
                    tenant_id=tenant_id,
                    context=provider_context,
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
                    attempt_id=(
                        data.get("attempt_id")
                        if isinstance(data, dict)
                        else getattr(data, "attempt_id", None)
                    ),
                    user_id=user_id,
                    tenant_id=tenant_id,
                    user_query=query or "",
                    success=True,
                    results=provider_res.text,
                    source=provider_res.source,
                    degraded=provider_res.degraded,
                    cached=provider_res.cached,
                    provider_id=provider_res.provider_id,
                    provider_metadata=provider_res.model_dump(
                        mode="json", exclude={"raw_payload"}
                    ),
                    structured_data=provider_res.structured_data,
                    quality_score=provider_res.quality_score,
                    payload_hash=hashlib.sha256(
                        provider_res.text.encode("utf-8")
                    ).hexdigest(),
                    domain="flight",
                    fetched_at=provider_res.fetched_at,
                    expires_at=provider_res.expires_at,
                    is_stale=provider_res.is_stale,
                    is_estimate=provider_res.is_estimate,
                ),
            )
            if await db_is_workflow_cancelled(
                tenant_id, correlation_id
            ) or not await db_is_workflow_current(
                tenant_id, trip_id or "", correlation_id
            ):
                if event.id:
                    await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
                return True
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
                {"stage": "flights_completed", "percentage": 50},
                tenant_id=tenant_id,
            )
            logger.info(f"Published flight results for trip {correlation_id}")
            return True
        except Exception as exc:  # noqa: BLE001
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
            return False


process_flight_event = handle_planning_initiated


async def main() -> None:
    await init_db_pool(service_name="flight_service")
    await event_bus.connect()
    loop = asyncio.get_running_loop()

    def handle_shutdown() -> None:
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


if __name__ == "__main__":
    asyncio.run(main())
