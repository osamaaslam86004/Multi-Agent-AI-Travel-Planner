"""
Weather Agent background worker subscribing to Redis Streams with OpenTelemetry tracing (P5-B18).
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
from services.common.schemas import (
    CloudEvent,
    PlanningInitiatedPayload,
    WeatherResultPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    extract_otel_context,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.contracts.streams import PLANNING_INITIATED, WEATHER_COMPLETED
from services.core.config import get_settings
from services.weather_service.provider import WeatherProvider

configure_structured_logging()
logger = logging.getLogger("travelbrain.weather_worker")
REDIS_URL = get_settings().redis.url
STREAM_IN = PLANNING_INITIATED
STREAM_OUT = WEATHER_COMPLETED
CONSUMER_GROUP = "cg-weather-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"weather-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="weather-service")
tracer = get_tracer("travelbrain.weather_worker")
event_bus = EventBus(redis_url=REDIS_URL)
provider = WeatherProvider(redis_url=REDIS_URL)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "weather-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="weather_service")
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
    site = web.TCPSite(runner, "0.0.0.0", 8080)
    await site.start()


async def handle_planning_initiated(
    event: CloudEvent[PlanningInitiatedPayload] | dict[str, Any],
) -> bool:
    event_obj: CloudEvent[Any]
    if isinstance(event, dict):
        e_id = event.get("id", "evt_dict_wt")
        e_type = event.get("type", "com.travelbrain.trip.planning.initiated")
        e_tenant = event.get("tenant_id", "default")
        data = event.get("data", {})
        event_obj = CloudEvent[dict[str, Any]](
            id=e_id, type=e_type, tenant_id=e_tenant, source="/tests", data=data
        )
    else:
        event_obj = event
    data = event_obj.data
    correlation_id = (
        data.get("correlation_id")
        if isinstance(data, dict)
        else getattr(data, "correlation_id", "corr_wt")
    ) or "corr_wt"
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
    set_log_context(correlation_id=correlation_id, tenant_id=tenant_id)
    requested_domains = (
        data.get("requested_domains")
        if isinstance(data, dict)
        else getattr(data, "requested_domains", None)
    )
    if requested_domains and "weather" not in requested_domains:
        logger.info(
            f"Weather domain not in requested_domains {requested_domains}; skipping event '{event_obj.id}'."
        )
        if event_obj.id:
            await db_mark_event_processed(tenant_id, event_obj.id, CONSUMER_GROUP)
        return True
    if event_obj.id and await db_is_event_processed(
        tenant_id, event_obj.id, CONSUMER_GROUP
    ):
        logger.info(f"Duplicate event '{event_obj.id}' already processed; skipping.")
        return True
    if await db_is_workflow_cancelled(tenant_id, correlation_id):
        if event_obj.id:
            await db_mark_event_processed(tenant_id, event_obj.id, CONSUMER_GROUP)
        return True
    if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
        if event_obj.id:
            await db_mark_event_processed(tenant_id, event_obj.id, CONSUMER_GROUP)
        return True
    query = (
        data.get("user_query")
        if isinstance(data, dict)
        else getattr(data, "user_query", "")
    )
    destination = (
        data.get("destination")
        if isinstance(data, dict)
        else getattr(data, "destination", None)
    )
    dates = (
        data.get("dates") if isinstance(data, dict) else getattr(data, "dates", None)
    )
    logger.info(f"Processing weather search for trip {correlation_id}")
    await db_update_domain_attempt_state(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        domain="weather",
        status="RUNNING",
    )
    carrier = {"traceparent": event_obj.traceparent} if event_obj.traceparent else {}
    otel_ctx = extract_otel_context(carrier)
    domain_timeout = get_settings().workflow.timeout_for("weather")
    with tracer.start_as_current_span("weather_worker.search", context=otel_ctx):
        await event_bus.publish_progress(
            correlation_id,
            {"stage": "weather_in_progress", "percentage": 35},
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
                    event_id=event_obj.id,
                    user_id=user_id,
                    traceparent=event_obj.traceparent,
                    deadline_seconds=domain_timeout,
                )
                provider_res = await provider.get_weather(
                    query=query or "weather",
                    destination=destination,
                    dates=dates,
                    tenant_id=tenant_id,
                    context=provider_context,
                )
            out_event = CloudEvent[WeatherResultPayload](
                id=f"{event_obj.id or correlation_id}:weather",
                source="/services/weather-agent",
                type="com.travelbrain.weather.completed.v1",
                subject=correlation_id,
                traceparent=event_obj.traceparent,
                data=WeatherResultPayload(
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
                    domain="weather",
                    fetched_at=provider_res.fetched_at,
                    expires_at=provider_res.expires_at,
                    is_stale=provider_res.is_stale,
                    is_estimate=provider_res.is_estimate,
                ),
            )
            if await db_is_workflow_cancelled(
                tenant_id, correlation_id
            ) or not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
                if event_obj.id:
                    await db_mark_event_processed(
                        tenant_id, event_obj.id, CONSUMER_GROUP
                    )
                return True
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="weather",
                status="COMPLETED",
            )
            await event_bus.publish(STREAM_OUT, out_event)
            if event_obj.id:
                await db_mark_event_processed(tenant_id, event_obj.id, CONSUMER_GROUP)
            await event_bus.publish_progress(
                correlation_id,
                {"stage": "weather_completed", "percentage": 60},
                tenant_id=tenant_id,
            )
            logger.info(f"Published weather results for trip {correlation_id}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Weather search failed for trip {correlation_id}: {exc}")
            await db_update_domain_attempt_state(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                domain="weather",
                status="FAILED",
                error_code="PROVIDER_ERROR",
            )
            out_event = CloudEvent[WeatherResultPayload](
                id=f"{event_obj.id or correlation_id}:weather",
                source="/services/weather-agent",
                type="com.travelbrain.weather.completed.v1",
                subject=correlation_id,
                traceparent=event_obj.traceparent,
                data=WeatherResultPayload(
                    correlation_id=correlation_id,
                    trip_id=trip_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    success=False,
                    results="Weather information currently unavailable.",
                    source="error",
                    degraded=True,
                    error=str(exc),
                ),
            )
            await event_bus.publish(STREAM_OUT, out_event)
            if event_obj.id:
                await db_mark_event_processed(tenant_id, event_obj.id, CONSUMER_GROUP)
            return False


process_weather_event = handle_planning_initiated


async def main() -> None:
    await init_db_pool(service_name="weather_service")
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
