"""
Destination Agent Background Worker subscribing to Redis Streams with OpenTelemetry tracing (Step 15 & Step 16).
"""

import asyncio
import hashlib
import logging
import os
import signal
from typing import Any

aioredis: Any
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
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
from services.common.schemas import (
    CloudEvent,
    DestinationResultPayload,
    PlanningInitiatedPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.contracts.streams import DESTINATIONS_COMPLETED, PLANNING_INITIATED
from services.core.config import get_settings
from services.destination_service.provider import DestinationProvider

configure_structured_logging()
logger = logging.getLogger("travelbrain.destination_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = PLANNING_INITIATED
STREAM_OUT = DESTINATIONS_COMPLETED
CONSUMER_GROUP = "cg-destination-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"destination-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="destination-service")
tracer = get_tracer("travelbrain.destination_worker")
event_bus = EventBus(redis_url=REDIS_URL)
provider = DestinationProvider(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "destination-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="destination_service")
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
    port = int(os.getenv("PORT", "8083"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Destination worker health probe server listening on port {port}")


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
    # Filter requested domains if domain-level selective regeneration is requested
    if requested_domains and "destination" not in requested_domains:
        logger.info(
            f"Destination domain not in requested_domains {requested_domains}; skipping event '{event.id}'."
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
    logger.info(f"Processing destination research for trip {correlation_id}")
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="destination",
        status="RUNNING",
    )
    target_dest = destination or query or "Global Destination"
    start_time = asyncio.get_event_loop().time()
    try:
        domain_timeout = get_settings().workflow.timeout_for("destination")
        async with asyncio.timeout(domain_timeout):
            prov_res = await provider.research_destination(
                destination=target_dest, tenant_id=tenant_id
            )
        elapsed_ms = (asyncio.get_event_loop().time() - start_time) * 1000.0
        out_payload = DestinationResultPayload(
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
            results=prov_res.text,
            source=prov_res.source,
            degraded=prov_res.degraded,
            cached=getattr(prov_res, "cached", False),
            provider_id=prov_res.provider_id,
            provider_metadata=prov_res.model_dump(mode="json", exclude={"raw_payload"}),
            structured_data=prov_res.structured_data,
            quality_score=prov_res.quality_score,
            payload_hash=hashlib.sha256(prov_res.text.encode("utf-8")).hexdigest(),
            domain="destination",
            fetched_at=prov_res.fetched_at,
            expires_at=prov_res.expires_at,
            is_stale=prov_res.is_stale,
            is_estimate=prov_res.is_estimate,
            latency_ms=elapsed_ms,
        )
        out_event = CloudEvent[DestinationResultPayload](
            source="service:destination-worker",
            type="travelbrain.destination.completed",
            subject=correlation_id,
            data=out_payload,
            traceparent=getattr(event, "traceparent", None),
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
            domain="destination",
            status="COMPLETED",
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Destination research failed for {correlation_id}: {exc}")
        err_payload = DestinationResultPayload(
            correlation_id=correlation_id,
            trip_id=trip_id,
            user_id=user_id,
            tenant_id=tenant_id,
            user_query=query,
            success=False,
            results="",
            error=str(exc),
            degraded=True,
        )
        out_event = CloudEvent[DestinationResultPayload](
            source="service:destination-worker",
            type="travelbrain.destination.completed",
            subject=correlation_id,
            data=err_payload,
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
            domain="destination",
            status="FAILED",
            error_code=str(exc),
        )
    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def main() -> None:
    logger.info("Starting Destination Worker...")
    await init_db_pool()
    await start_health_server()
    await event_bus.connect()

    async def _on_event(raw_evt: dict[str, Any]) -> None:
        try:
            cloud_evt = CloudEvent[PlanningInitiatedPayload](**raw_evt)
            await handle_planning_initiated(cloud_evt)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Error handling event in destination worker: {exc}")

    consumer_task = asyncio.create_task(
        event_bus.consume(
            stream_name=STREAM_IN,
            group_name=CONSUMER_GROUP,
            consumer_name=CONSUMER_NAME,
            handler=_on_event,
            stop_event=stop_event,
        )
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: stop_event.set())
    logger.info("Destination Worker running. Waiting for events...")
    await stop_event.wait()
    logger.info("Destination Worker shutting down...")
    await consumer_task


if __name__ == "__main__":
    asyncio.run(main())
