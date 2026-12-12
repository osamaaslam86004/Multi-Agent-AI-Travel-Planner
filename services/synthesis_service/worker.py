"""Synthesis & Itinerary Worker: Scatter-Gather Barrier Aggregator and LLM Orchestrator across 7 Domains.
Uses State Machine Barrier (GATHERING -> SYNTHESIZING -> DONE), Deadline ZSET with Janitor,
Off-consume-loop bounded semaphore execution, single-call LLM synthesis, PII Redaction,
Traceparent Context Propagation, Structured Logging, Conflict Detection, and Health Probes.
"""

import asyncio
import logging
import os
import signal
from typing import Any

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
    record_llm_usage,
)
from services.common.event_bus import EventBus
from services.common.pii_redactor import redact_pii, sanitize_tool_output
from services.common.schemas import (
    CloudEvent,
    SynthesisCompletedPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    get_tracer,
    set_log_context,
    setup_telemetry,
)
from services.core.config import get_settings
from services.synthesis_service.barrier import BarrierStateMachine
from services.synthesis_service.synthesizer import (
    SynthesisEngine,
    detect_domain_conflicts,
    normalize_synthesis_output,
)

configure_structured_logging()
logger = logging.getLogger("travelbrain.synthesis_worker")
REDIS_URL = get_settings().redis.url

STREAM_FLIGHTS = "stream:travel:flights:completed"
STREAM_HOTELS = "stream:travel:hotels:completed"
STREAM_WEATHER = "stream:travel:weather:completed"
STREAM_DESTINATIONS = "stream:travel:destinations:completed"
STREAM_ACTIVITIES = "stream:travel:activities:completed"
STREAM_TRANSPORT = "stream:travel:transport:completed"
STREAM_REQUIREMENTS = "stream:travel:requirements:completed"
STREAM_OUT = "stream:travel:synthesis:completed"

CONSUMER_GROUP = "cg-synthesis-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"synthesis-worker-{HOSTNAME}-{os.getpid()}"

setup_telemetry(service_name="synthesis-service")
tracer = get_tracer("travelbrain.synthesis_worker")
event_bus = EventBus(redis_url=REDIS_URL)
engine = SynthesisEngine()
barrier_sm: BarrierStateMachine | None = None
synthesis_semaphore = asyncio.Semaphore(10)
stop_event = asyncio.Event()
is_healthy = True


async def handle_liveness(request: web.Request) -> web.Response:
    return web.json_response({"status": "UP", "service": "synthesis-worker"})


async def handle_readiness(request: web.Request) -> web.Response:
    db_ok = await db_health_check(service_name="synthesis_service")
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
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Synthesis worker health probe server listening on port 8080")


async def execute_synthesis(
    correlation_id: str,
    tenant_id: str,
    traceparent: str | None = None,
) -> None:
    async with synthesis_semaphore:
        if not barrier_sm:
            return
        data = await barrier_sm.get_barrier_data(correlation_id, tenant_id=tenant_id)
        if not data:
            return
        raw_tenant_id = data.get("tenant_id")
        trip_id = data.get("trip_id")
        if (
            not isinstance(raw_tenant_id, str)
            or not raw_tenant_id.strip()
            or not trip_id
        ):
            raise ValueError(
                "Durable synthesis barrier is missing tenant_id or trip_id"
            )
        tenant_id = raw_tenant_id.strip()
        set_log_context(correlation_id=correlation_id, tenant_id=tenant_id)
        logger.info(f"Executing off-loop synthesis for trip '{correlation_id}'")

        if data.get("status") == "CANCELLED" or await db_is_workflow_cancelled(
            tenant_id, correlation_id
        ):
            logger.warning(
                f"Workflow {correlation_id} cancelled; skipping synthesis execution."
            )
            return

        if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
            logger.warning(
                f"Workflow {correlation_id} no longer current; skipping synthesis execution."
            )
            return

        await db_update_domain_attempt_state(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            domain="synthesis",
            status="RUNNING",
        )

        await event_bus.publish_progress(
            correlation_id,
            {
                "stage": "synthesis_in_progress",
                "message": "Synthesizing multi-agent intelligence into executive trip dossier...",
                "percentage": 75,
            },
            tenant_id=tenant_id,
        )

        raw_query = data.get("user_query", "")
        user_id = data.get("user_id", "guest")

        raw_flights = data.get("flight_results", "")
        raw_hotels = data.get("hotel_results", "")
        raw_weather = data.get("weather_results", "")
        raw_dest = data.get("destination_results", "")
        raw_act = data.get("activities_results", "")
        raw_trans = data.get("transport_results", "")
        raw_req = data.get("requirements_results", "")

        flight_degraded = data.get("flight_degraded", "false").lower() == "true"
        hotel_degraded = data.get("hotel_degraded", "false").lower() == "true"
        weather_degraded = data.get("weather_degraded", "false").lower() == "true"
        dest_degraded = data.get("destination_degraded", "false").lower() == "true"
        act_degraded = data.get("activities_degraded", "false").lower() == "true"
        trans_degraded = data.get("transport_degraded", "false").lower() == "true"
        req_degraded = data.get("requirements_degraded", "false").lower() == "true"

        clean_query = redact_pii(raw_query)
        clean_flights = sanitize_tool_output(raw_flights, max_length=3000)
        clean_hotels = sanitize_tool_output(raw_hotels, max_length=3000)
        clean_weather = sanitize_tool_output(raw_weather, max_length=3000)
        clean_dest = sanitize_tool_output(raw_dest, max_length=3000)
        clean_act = sanitize_tool_output(raw_act, max_length=3000)
        clean_trans = sanitize_tool_output(raw_trans, max_length=3000)
        clean_req = sanitize_tool_output(raw_req, max_length=3000)

        conflicts = detect_domain_conflicts(
            clean_query,
            clean_flights,
            clean_hotels,
            clean_weather,
            clean_dest,
            clean_act,
            clean_trans,
            clean_req,
        )

        carrier = {"traceparent": traceparent} if traceparent else {}
        otel_ctx = (
            TraceContextTextMapPropagator().extract(carrier)
            if TraceContextTextMapPropagator is not None
            else None
        )

        synthesis_timeout = get_settings().workflow.synthesis_timeout_seconds
        with tracer.start_as_current_span("synthesis.execute", context=otel_ctx):
            async with asyncio.timeout(synthesis_timeout):
                itinerary, final_response = await engine.synthesize_plan(
                    user_query=clean_query,
                    flight_results=clean_flights,
                    hotel_results=clean_hotels,
                    weather_results=clean_weather,
                    destination_results=clean_dest,
                    activities_results=clean_act,
                    transport_results=clean_trans,
                    requirements_results=clean_req,
                    tenant_id=tenant_id,
                )

        workflow_mode = data.get("workflow_mode") or data.get("mode") or "full"
        target_day = (
            int(data["target_day"])
            if data.get("target_day") is not None
            and str(data.get("target_day")).isdigit()
            else None
        )
        target_section = data.get("target_section")
        preserve_user_edits = (
            str(data.get("preserve_user_edits", "true")).lower() == "true"
        )
        expected_version = (
            int(data["expected_version_number"])
            if data.get("expected_version_number") is not None
            and str(data.get("expected_version_number")).isdigit()
            else None
        )

        gen_items, gen_budgets = normalize_synthesis_output(
            clean_query, itinerary, final_response
        )

        out_payload = SynthesisCompletedPayload(
            correlation_id=correlation_id,
            user_id=user_id,
            tenant_id=tenant_id,
            trip_id=trip_id,
            user_query=clean_query,
            flight_results=clean_flights,
            hotel_results=clean_hotels,
            weather_results=clean_weather,
            destination_results=clean_dest,
            activities_results=clean_act,
            transport_results=clean_trans,
            requirements_results=clean_req,
            itinerary=itinerary,
            final_response=final_response,
            flight_degraded=flight_degraded,
            hotel_degraded=hotel_degraded,
            weather_degraded=weather_degraded,
            destination_degraded=dest_degraded,
            activities_degraded=act_degraded,
            transport_degraded=trans_degraded,
            requirements_degraded=req_degraded,
            conflict_warnings=conflicts,
            workflow_mode=workflow_mode,
            mode=workflow_mode,
            target_day=target_day,
            target_section=target_section,
            preserve_user_edits=preserve_user_edits,
            expected_version_number=expected_version,
            itinerary_items=gen_items,
            budget_entries=gen_budgets,
            llm_calls=1,
        )

        out_event = CloudEvent[SynthesisCompletedPayload](
            id=f"{correlation_id}:synthesis:{expected_version if expected_version is not None else 'base'}",
            source="/services/synthesis-service",
            type="com.travelbrain.synthesis.completed.v1",
            subject=correlation_id,
            traceparent=traceparent,
            data=out_payload,
        )

        if await db_is_workflow_cancelled(tenant_id, correlation_id):
            logger.warning(
                f"Workflow {correlation_id} cancelled before publishing synthesis; dropping."
            )
            return

        if not await db_is_workflow_current(tenant_id, trip_id, correlation_id):
            logger.warning(
                f"Workflow {correlation_id} no longer current before publishing synthesis; dropping."
            )
            return

        last_llm = engine.last_result
        if last_llm:
            await record_llm_usage(
                tenant_id=tenant_id,
                user_id=user_id,
                correlation_id=correlation_id,
                provider=last_llm.provider_name,
                model=last_llm.model_name,
                prompt_tokens=last_llm.token_usage.get("prompt_tokens", 0),
                completion_tokens=last_llm.token_usage.get("completion_tokens", 0),
                total_tokens=last_llm.token_usage.get("total_tokens", 0),
                latency_ms=last_llm.latency_ms,
            )

        await event_bus.publish(STREAM_OUT, out_event)

        await db_update_domain_attempt_state(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            domain="synthesis",
            status="COMPLETED",
        )

        await event_bus.publish_progress(
            correlation_id,
            {
                "stage": "completed",
                "message": "Trip planning complete!",
                "percentage": 100,
                "final_response": final_response,
                "itinerary": itinerary,
                "degraded": (
                    flight_degraded
                    or hotel_degraded
                    or weather_degraded
                    or dest_degraded
                    or act_degraded
                    or trans_degraded
                    or req_degraded
                ),
            },
            tenant_id=tenant_id,
        )

        if barrier_sm:
            await barrier_sm.mark_done(correlation_id, tenant_id=tenant_id)
        logger.info(f"Synthesis completed successfully for trip '{correlation_id}'")


_background_tasks: set[asyncio.Task[Any]] = set()


def _spawn_synthesis_task(
    correlation_id: str, tenant_id: str, traceparent: str | None = None
) -> None:
    task = asyncio.create_task(
        execute_synthesis(correlation_id, tenant_id=tenant_id, traceparent=traceparent)
    )
    _background_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        _background_tasks.discard(t)
        if not t.cancelled() and t.exception():
            logger.error(
                f"Synthesis task failed for '{correlation_id}': {t.exception()}"
            )

    task.add_done_callback(_on_done)


async def handle_planning_initiated(event: CloudEvent[Any]) -> None:
    data = event.data if isinstance(event.data, dict) else event.data.model_dump()
    cid = data.get("correlation_id")
    tenant_id = data.get("tenant_id")
    trip_id = data.get("trip_id")
    if not cid or not tenant_id or not str(tenant_id).strip() or not trip_id:
        raise ValueError(
            "Planning event is missing correlation_id, tenant_id, or trip_id"
        )
    tenant_id = str(tenant_id).strip()
    set_log_context(correlation_id=cid, tenant_id=tenant_id)

    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        return

    if await db_is_workflow_cancelled(
        tenant_id, cid
    ) or not await db_is_workflow_current(tenant_id, trip_id, cid):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return

    req_domains = data.get("requested_domains")

    if barrier_sm:
        await barrier_sm.init_barrier(
            correlation_id=cid,
            user_query=data.get("user_query", ""),
            user_id=data.get("user_id", "guest"),
            tenant_id=tenant_id,
            trip_id=trip_id,
            workflow_mode=data.get("workflow_mode") or data.get("mode"),
            target_day=data.get("target_day"),
            target_section=data.get("target_section"),
            preserve_user_edits=data.get("preserve_user_edits"),
            expected_version_number=data.get("expected_version_number"),
            requested_domains=req_domains,
        )
        claimed = await barrier_sm.try_claim_synthesis(cid, tenant_id=tenant_id)
        if claimed:
            _spawn_synthesis_task(
                cid, tenant_id=tenant_id, traceparent=event.traceparent
            )

    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def handle_agent_completed(event: CloudEvent[Any], domain: str) -> None:
    data = event.data if isinstance(event.data, dict) else event.data.model_dump()
    cid = data.get("correlation_id")
    tenant_id = data.get("tenant_id")
    trip_id = data.get("trip_id")
    if not cid or not tenant_id or not str(tenant_id).strip() or not trip_id:
        raise ValueError(
            "Domain result event is missing correlation_id, tenant_id, or trip_id"
        )
    tenant_id = str(tenant_id).strip()
    set_log_context(correlation_id=cid, tenant_id=tenant_id)

    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        return

    if await db_is_workflow_cancelled(
        tenant_id, cid
    ) or not await db_is_workflow_current(tenant_id, trip_id, cid):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return

    if barrier_sm:
        await barrier_sm.record_agent_result(
            correlation_id=cid,
            domain=domain,
            results=data.get("results", ""),
            source=data.get("source", "unknown"),
            degraded=data.get("degraded", False),
            tenant_id=tenant_id,
        )
        claimed = await barrier_sm.try_claim_synthesis(cid, tenant_id=tenant_id)
        if claimed:
            _spawn_synthesis_task(
                cid, tenant_id=tenant_id, traceparent=event.traceparent
            )

    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def janitor_loop() -> None:
    while not stop_event.is_set():
        try:
            if barrier_sm:
                expired_items = await barrier_sm.check_expired_barriers()
                for tenant_id, cid in expired_items:
                    _spawn_synthesis_task(cid, tenant_id=tenant_id)
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            logger.debug(f"Janitor loop scan exception: {exc}")
        await asyncio.sleep(1.0)


async def main() -> None:
    global barrier_sm
    await init_db_pool(service_name="synthesis_service")
    await event_bus.connect()
    barrier_sm = BarrierStateMachine(event_bus.client, default_deadline_seconds=15.0)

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
    janitor_task = asyncio.create_task(janitor_loop())

    try:
        await asyncio.gather(
            event_bus.consume(
                "stream:travel:planning:initiated",
                "cg-synthesis-init",
                f"{CONSUMER_NAME}-init",
                handle_planning_initiated,
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_FLIGHTS,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-fl",
                lambda evt: handle_agent_completed(evt, "flight"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_HOTELS,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-ht",
                lambda evt: handle_agent_completed(evt, "hotel"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_WEATHER,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-wt",
                lambda evt: handle_agent_completed(evt, "weather"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_DESTINATIONS,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-dest",
                lambda evt: handle_agent_completed(evt, "destination"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_ACTIVITIES,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-act",
                lambda evt: handle_agent_completed(evt, "activities"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_TRANSPORT,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-trans",
                lambda evt: handle_agent_completed(evt, "transport"),
                stop_event=stop_event,
            ),
            event_bus.consume(
                STREAM_REQUIREMENTS,
                CONSUMER_GROUP,
                f"{CONSUMER_NAME}-req",
                lambda evt: handle_agent_completed(evt, "requirements"),
                stop_event=stop_event,
            ),
        )
    finally:
        janitor_task.cancel()
        await event_bus.close()
        logger.info("Synthesis worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
