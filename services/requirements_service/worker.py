"""
Requirements Agent Background Worker subscribing to Redis Streams with OpenTelemetry tracing (Step 21 & 22).
"""

import asyncio
import hashlib
import json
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
from services.common.schemas import (
    CloudEvent,
    PlanningInitiatedPayload,
    RequirementsResultPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.contracts.streams import PLANNING_INITIATED, REQUIREMENTS_COMPLETED
from services.core.config import get_settings
from services.requirements_service.contracts import RequirementsSearchRequest
from services.requirements_service.provider import RequirementsProvider

configure_structured_logging()
logger = logging.getLogger("travelbrain.requirements_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = PLANNING_INITIATED
STREAM_OUT = REQUIREMENTS_COMPLETED
CONSUMER_GROUP = "cg-requirements-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"requirements-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="requirements-service")
tracer = get_tracer("travelbrain.requirements_worker")
event_bus = EventBus(redis_url=REDIS_URL)
provider = RequirementsProvider(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "requirements-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="requirements_service")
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
    site = web.TCPSite(runner, "0.0.0.0", 8096)
    await site.start()
    logger.info("Requirements worker health HTTP server running on port 8096")


async def process_planning_event(event_id: str, cloud_event: CloudEvent[Any]) -> None:
    raw_data = cloud_event.data
    if isinstance(raw_data, str):
        payload_dict = json.loads(raw_data)
    elif isinstance(raw_data, dict):
        payload_dict = raw_data
    else:
        payload_dict = raw_data.model_dump()
    planning_payload = PlanningInitiatedPayload(**payload_dict)
    correlation_id = planning_payload.correlation_id or cloud_event.id
    tenant_id = planning_payload.tenant_id or "default"
    attempt_id = planning_payload.attempt_id
    trip_id = planning_payload.trip_id
    if not trip_id:
        raise ValueError("Requirements workflow event is missing trip_id")
    set_log_context(correlation_id=correlation_id, tenant_id=tenant_id)
    # Domain filtering check
    req_domains = getattr(planning_payload, "requested_domains", None) or []
    if req_domains and not any(
        d in req_domains for d in ("requirements", "safety", "visa", "all")
    ):
        logger.info(
            "Skipping requirements worker for trip %s - requested domains %s",
            trip_id,
            req_domains,
        )
        return
    # Check Idempotency & Fencing
    if await db_is_event_processed(tenant_id, event_id, CONSUMER_GROUP):
        logger.info(
            "Event %s already processed by consumer group %s", event_id, CONSUMER_GROUP
        )
        return
    if await db_is_workflow_cancelled(tenant_id, correlation_id):
        logger.warning(
            "Workflow cancelled for trip %s - aborting requirements search", trip_id
        )
        await db_mark_event_processed(tenant_id, event_id, CONSUMER_GROUP)
        return
    if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
        logger.warning(
            "Stale attempt %s for trip %s - aborting requirements search",
            attempt_id,
            trip_id,
        )
        return
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="requirements",
        status="RUNNING",
    )
    with tracer.start_as_current_span("requirements_worker_process") as span:
        span.set_attribute("tenant_id", tenant_id)
        span.set_attribute("correlation_id", correlation_id)
        if trip_id:
            span.set_attribute("trip_id", trip_id)
        try:
            req_dto = RequirementsSearchRequest(
                destination=planning_payload.destination or "Japan",
                origin_nationality=getattr(
                    planning_payload, "origin_nationality", None
                ),
                origin_residency=getattr(planning_payload, "origin_residency", None),
                transit_country=getattr(planning_payload, "transit_country", None),
                travel_dates=planning_payload.dates,
            )
            domain_timeout = get_settings().workflow.timeout_for("requirements")
            async with asyncio.timeout(domain_timeout):
                payload = await provider.search_requirements(
                    request=req_dto, tenant_id=tenant_id
                )
            result_event = RequirementsResultPayload(
                correlation_id=correlation_id,
                trip_id=trip_id,
                attempt_id=getattr(planning_payload, "attempt_id", None),
                user_id=planning_payload.user_id,
                tenant_id=tenant_id,
                user_query=planning_payload.user_query,
                success=True,
                results=json.dumps(payload.model_dump()),
                source=payload.provider_id,
                degraded=payload.degraded,
                cached=payload.cached,
                provider_id=payload.provider_id,
                provider_metadata={
                    "provider_id": payload.provider_id,
                    "status": payload.status.value,
                    "quality_score": getattr(payload, "confidence_score", None),
                    "fetched_at": payload.retrieved_at,
                    "warnings": payload.conflict_warnings,
                    "operation": "requirements_research",
                    "official_source_preferred": True,
                },
                structured_data=payload.model_dump(mode="json"),
                quality_score=getattr(payload, "confidence_score", 0.7),
                payload_hash=hashlib.sha256(
                    json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode(
                        "utf-8"
                    )
                ).hexdigest(),
                domain="requirements",
                fetched_at=payload.retrieved_at,
                is_stale=False,
                latency_ms=payload.latency_ms,
            )
            out_ce = CloudEvent[dict[str, Any]](
                type="travel.requirements.completed",
                source="requirements-worker",
                data=result_event.model_dump(),
                tenant_id=tenant_id,
                correlation_id=correlation_id,
            )
            if await db_is_workflow_cancelled(
                tenant_id, correlation_id
            ) or not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
                await db_mark_event_processed(tenant_id, event_id, CONSUMER_GROUP)
                return
            await event_bus.publish(STREAM_OUT, out_ce)
            await db_mark_event_processed(tenant_id, event_id, CONSUMER_GROUP)
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="requirements",
                status="COMPLETED",
            )
            logger.info("Successfully processed requirements for trip %s", trip_id)
        except Exception as exc:
            logger.exception("Failed to process requirements for trip %s", trip_id)
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="requirements",
                status="FAILED",
                error_code=str(exc),
            )


async def main() -> None:
    await init_db_pool()
    await start_health_server()
    await event_bus.create_consumer_group(STREAM_IN, CONSUMER_GROUP)
    logger.info(
        "Requirements worker starting consuming from %s with group %s",
        STREAM_IN,
        CONSUMER_GROUP,
    )
    while not stop_event.is_set():
        try:
            events = await event_bus.read_group(
                STREAM_IN, CONSUMER_GROUP, CONSUMER_NAME, count=5, block_ms=2000
            )
            for evt_id, cloud_evt in events:
                await process_planning_event(evt_id, cloud_evt)
        except asyncio.CancelledError:
            break
        except Exception as exc:  # noqa: BLE001
            logger.error("Error in consumer loop: %s", exc)
            await asyncio.sleep(1)


if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)
    loop.run_until_complete(main())
