"""
Ground Transportation Agent Background Worker subscribing to Redis Streams with OpenTelemetry tracing (Phase 5.5).
"""

import asyncio
import hashlib
import json
import logging
import os
import signal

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
from services.common.provider_models import TransportSearchRequest
from services.common.schemas import (
    CloudEvent,
    PlanningInitiatedPayload,
    TransportResultPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.contracts.streams import PLANNING_INITIATED, TRANSPORT_COMPLETED
from services.core.config import get_settings
from services.transport_service.contracts import TransportContext
from services.transport_service.provider import TransportProvider

configure_structured_logging()
logger = logging.getLogger("travelbrain.transport_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = PLANNING_INITIATED
STREAM_OUT = TRANSPORT_COMPLETED
CONSUMER_GROUP = "cg-transport-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"transport-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="transport-service")
tracer = get_tracer("travelbrain.transport_worker")
event_bus = EventBus(redis_url=REDIS_URL)
provider = TransportProvider(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "transport-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="transport_service")
    redis_ok = await event_bus.health_check()
    env = get_settings().app.environment.lower()
    if (not db_ok or not redis_ok) and env in ("production", "staging"):
        return web.json_response({"status": "UNHEALTHY"}, status=503)
    if is_healthy and not stop_event.is_set():
        return web.json_response({"status": "READY"})
    return web.json_response({"status": "DRAINING"}, status=503)


async def start_health_server() -> None:
    app = web.Application()
    app.router.add_get("/health/live", handle_liveness)
    app.router.add_get("/health/ready", handle_readiness)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8086"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Transport worker health probe server listening on port {port}")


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
        else getattr(data, "tenant_id", "default")
    )
    tenant_id = str(tenant_id).strip() or "default"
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
    requested_domains = (
        data.get("requested_domains")
        if isinstance(data, dict)
        else getattr(data, "requested_domains", None)
    )
    set_log_context(
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        traceparent=event.traceparent,
    )
    # Domain filtering check
    if requested_domains:
        valid_targets = {"transport", "ground_transport", "transit"}
        if not any(d in valid_targets for d in requested_domains):
            logger.info(
                f"Transport domain not in requested_domains {requested_domains}; skipping event '{event.id}'."
            )
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
            return
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        logger.info(f"Duplicate event '{event.id}' already processed; skipping.")
        return
    if await db_is_workflow_cancelled(tenant_id, correlation_id):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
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
    origin_loc = departure_city or "Origin Airport"
    dest_loc = destination or query or "Destination City"
    logger.info(
        f"Processing transport search for trip {correlation_id} from {origin_loc} to {dest_loc}"
    )
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="transport",
        status="RUNNING",
    )
    req = TransportSearchRequest(
        origin=origin_loc,
        destination=dest_loc,
    )
    t_context = TransportContext(
        tenant_id=tenant_id,
        trip_id=trip_id,
        correlation_id=correlation_id,
        event_id=event.id,
    )
    start_time = asyncio.get_event_loop().time()
    try:
        domain_timeout = get_settings().workflow.timeout_for("transport")
        async with asyncio.timeout(domain_timeout):
            search_res = await provider.search_transport(req, t_context)
        elapsed_ms = (asyncio.get_event_loop().time() - start_time) * 1000.0
        out_payload = TransportResultPayload(
            correlation_id=correlation_id,
            trip_id=trip_id,
            attempt_id=(
                data.get("attempt_id")
                if isinstance(data, dict)
                else getattr(data, "attempt_id", None)
            ),
            user_id=user_id,
            tenant_id=tenant_id,
            user_query=query,
            success=True,
            results=json.dumps(search_res.model_dump(mode="json")),
            source="transport_service",
            degraded=search_res.degraded,
            cached=search_res.status.value == "CACHED",
            provider_id="transport_provider_facade",
            provider_metadata={
                "provider_id": "transport_provider_facade",
                "status": search_res.status.value,
                "quality_score": search_res.confidence_score,
                "fetched_at": search_res.retrieved_at,
                "warnings": search_res.warnings,
                "operation": "search",
            },
            structured_data=search_res.model_dump(mode="json"),
            quality_score=search_res.confidence_score,
            payload_hash=hashlib.sha256(
                json.dumps(search_res.model_dump(mode="json"), sort_keys=True).encode(
                    "utf-8"
                )
            ).hexdigest(),
            fetched_at=search_res.retrieved_at,
            is_estimate=search_res.status.value in {"ESTIMATED", "FALLBACK"},
            domain="transport",
            latency_ms=elapsed_ms,
        )
        out_event = CloudEvent[TransportResultPayload](
            source="transport-service",
            type="travel.transport.completed",
            subject=correlation_id,
            traceparent=event.traceparent,
            data=out_payload,
        )
        if await db_is_workflow_cancelled(
            tenant_id, correlation_id
        ) or not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
            return
        await event_bus.publish(STREAM_OUT, out_event)
        await db_update_domain_attempt_state(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            domain="transport",
            status="COMPLETED",
        )
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        logger.info(f"Successfully processed ground transport for {correlation_id}")
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Transport search failed for {correlation_id}: {exc}")
        await db_update_domain_attempt_state(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            domain="transport",
            status="FAILED",
            error_code=str(exc),
        )
        err_payload = TransportResultPayload(
            correlation_id=correlation_id,
            trip_id=trip_id,
            user_id=user_id,
            tenant_id=tenant_id,
            user_query=query,
            success=False,
            degraded=True,
            source="error",
            results=json.dumps({"error": str(exc), "routes": []}),
            provider_id="transport_provider_facade",
            domain="transport",
            error=str(exc),
        )
        err_event = CloudEvent[TransportResultPayload](
            source="transport-service",
            type="travel.transport.completed",
            subject=correlation_id,
            traceparent=event.traceparent,
            data=err_payload,
        )
        if await db_is_workflow_cancelled(
            tenant_id, correlation_id
        ) or not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
            if event.id:
                await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
            return
        await event_bus.publish(STREAM_OUT, err_event)
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def main() -> None:
    await init_db_pool()
    await start_health_server()
    logger.info("Ground Transport worker started and listening...")
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: stop_event.set())
    try:
        await event_bus.subscribe(
            stream_name=STREAM_IN,
            group_name=CONSUMER_GROUP,
            consumer_name=CONSUMER_NAME,
            handler=handle_planning_initiated,
            stop_event=stop_event,
            payload_type=PlanningInitiatedPayload,
        )
    finally:
        await provider.close()
        logger.info("Transport worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
