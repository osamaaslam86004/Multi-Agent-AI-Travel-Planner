"""Synthesis & Itinerary Worker: Scatter-Gather Barrier Aggregator and LLM Orchestrator across 7 Domains.
Uses State Machine Barrier (GATHERING -> SYNTHESIZING -> DONE), Deadline ZSET with Janitor,
Off-consume-loop bounded semaphore execution, single-call LLM synthesis, PII Redaction,
Traceparent Context Propagation, Structured Logging, Conflict Detection, and Health Probes.
"""

import asyncio
import hashlib
import json
import logging
import os
import signal
import time
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

TraceContextTextMapPropagator: Any = None
try:
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )
except ImportError:
    pass
from services.common.cache.acceptance import evaluate_semantic_cache_acceptance
from services.common.cache.invalidation_consumer import SemanticCacheInvalidationConsumer
from services.common.db import (
    db_get_tenant_policy,
    db_get_user_preferences,
    db_health_check,
    db_is_event_processed,
    db_is_workflow_cancelled,
    db_is_workflow_current,
    db_mark_event_processed,
    db_record_ai_generation,
    db_record_provider_provenance,
    db_record_provider_quality_observation,
    db_record_provider_usage,
    db_reserve_ai_budget,
    db_settle_ai_budget,
    db_update_domain_attempt_state,
    init_db_pool,
    record_llm_usage,
)
from services.common.event_bus import EventBus
from services.common.personalization import (
    CurrentTripPreferences,
    resolve_preferences,
)
from services.common.pii_redactor import redact_pii, sanitize_tool_output
from services.common.providers.quality import ProviderQualityEvaluator
from services.common.schemas import (
    CloudEvent,
    ProviderResult,
    SynthesisCompletedPayload,
)
from services.common.telemetry import (
    configure_structured_logging,
    get_tracer,
    set_log_context,
    setup_telemetry,
    traced_event_handler,
)
from services.contracts.streams import (
    ACTIVITIES_COMPLETED,
    DESTINATIONS_COMPLETED,
    FLIGHTS_COMPLETED,
    HOTELS_COMPLETED,
    REQUIREMENTS_COMPLETED,
    SYNTHESIS_COMPLETED,
    TRANSPORT_COMPLETED,
    WEATHER_COMPLETED,
)
from services.core.config import get_settings
from services.synthesis_service.barrier import BarrierStateMachine
from services.synthesis_service.itinerary_contracts import project_to_legacy
from services.synthesis_service.synthesizer import (
    SynthesisEngine,
    detect_domain_conflicts,
)

configure_structured_logging()
logger = logging.getLogger("travelbrain.synthesis_worker")
REDIS_URL = get_settings().redis.url
STREAM_FLIGHTS = FLIGHTS_COMPLETED
STREAM_HOTELS = HOTELS_COMPLETED
STREAM_WEATHER = WEATHER_COMPLETED
STREAM_DESTINATIONS = DESTINATIONS_COMPLETED
STREAM_ACTIVITIES = ACTIVITIES_COMPLETED
STREAM_TRANSPORT = TRANSPORT_COMPLETED
STREAM_REQUIREMENTS = REQUIREMENTS_COMPLETED
STREAM_OUT = SYNTHESIS_COMPLETED
CACHE_INVALIDATION_STREAM = "stream:travel:cache:invalidation"
CONSUMER_GROUP = "cg-synthesis-service"
HOSTNAME = os.getenv("HOSTNAME") or os.getenv("POD_NAME") or "local-worker"
CONSUMER_NAME = f"synthesis-worker-{HOSTNAME}-{os.getpid()}"
setup_telemetry(service_name="synthesis-service")
tracer = get_tracer("travelbrain.synthesis_worker")
event_bus = EventBus(redis_url=REDIS_URL)
engine = SynthesisEngine()
cache_invalidation_consumer = SemanticCacheInvalidationConsumer()
barrier_sm: BarrierStateMachine | None = None
synthesis_semaphore = asyncio.Semaphore(10)
stop_event = asyncio.Event()
is_healthy = True


async def persist_generation_record(record: dict[str, Any]) -> str:
    """Persist a generation while retaining its workflow attribution in the trace."""
    with tracer.start_as_current_span("ai.persistence.generation") as span:
        for key, value in (
            ("tenant_id", record.get("tenant_id")),
            ("trip_id", record.get("trip_id")),
            ("correlation_id", record.get("correlation_id")),
            ("attempt_id", record.get("attempt_id")),
            ("task", record.get("task_name")),
            ("status", record.get("status")),
        ):
            if value is not None:
                span.set_attribute(f"ai.{key}", str(value))
        generation_id = await db_record_ai_generation(record)
        span.set_attribute("ai.generation_id", generation_id)
        return generation_id


async def persist_attributed_record(span_name: str, writer: Any, record: dict[str, Any]) -> Any:
    """Trace provider evidence/usage persistence with workflow identifiers."""
    with tracer.start_as_current_span(span_name) as span:
        for key in ("tenant_id", "trip_id", "correlation_id", "attempt_id", "event_id", "domain"):
            if record.get(key) is not None:
                span.set_attribute(f"ai.{key}", str(record[key]))
        return await writer(record)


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
        if not isinstance(raw_tenant_id, str) or not raw_tenant_id.strip() or not trip_id:
            raise ValueError("Durable synthesis barrier is missing tenant_id or trip_id")
        tenant_id = raw_tenant_id.strip()
        set_log_context(correlation_id=correlation_id, tenant_id=tenant_id)
        logger.info(f"Executing off-loop synthesis for trip '{correlation_id}'")
        if data.get("status") == "CANCELLED" or await db_is_workflow_cancelled(
            tenant_id, correlation_id
        ):
            logger.warning(f"Workflow {correlation_id} cancelled; skipping synthesis execution.")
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
        attempt_id = data.get("attempt_id")
        generation_id = (
            "gen_"
            + hashlib.sha256(
                f"{tenant_id}:{trip_id}:{attempt_id or correlation_id}:synthesis".encode()
            ).hexdigest()[:16]
        )
        provider_results_metadata: dict[str, dict[str, Any]] = {}
        for domain_name in (
            "flight",
            "hotel",
            "weather",
            "destination",
            "activities",
            "transport",
            "requirements",
        ):
            raw_metadata = data.get(f"{domain_name}_metadata")
            if raw_metadata:
                try:
                    parsed_metadata = json.loads(raw_metadata)
                    if isinstance(parsed_metadata, dict):
                        provider_results_metadata[domain_name] = parsed_metadata
                except (TypeError, ValueError, json.JSONDecodeError):
                    logger.warning(
                        "Ignoring malformed provider metadata for domain %s",
                        domain_name,
                    )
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
                generation_started = time.perf_counter()
                from services.common.llm.cost import estimate_max_request_cost

                cost_input = (
                    f"{clean_query} {clean_flights} {clean_hotels} {clean_weather} "
                    f"{clean_dest} {clean_act} {clean_trans} {clean_req} "
                    f"{json.dumps(provider_results_metadata, sort_keys=True, default=str)}"
                )
                configured_providers = [
                    "local_huggingface" if name == "local" else name
                    for name in get_settings().llm.enabled_models
                ]
                per_call_estimate = estimate_max_request_cost(
                    cost_input, configured_providers, 4096
                )
                reserved_generation_cost = (
                    per_call_estimate.estimated_usd * 3 * max(1, len(configured_providers))
                )
                reservation_key = f"{tenant_id}:{attempt_id or correlation_id}:synthesis:model_call"
                reserved = await db_reserve_ai_budget(
                    {
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "trip_id": trip_id,
                        "attempt_id": attempt_id,
                        "agent_id": "travelbrain.synthesis",
                        "idempotency_key": reservation_key,
                        "reserved_usd": reserved_generation_cost,
                    },
                    get_settings().llm.workflow_cost_budget_usd,
                    tenant_budget_usd=get_settings().llm.tenant_cost_budget_usd,
                    user_budget_usd=get_settings().llm.user_cost_budget_usd,
                    agent_budget_usd=get_settings().llm.per_agent_cost_budget_usd,
                )
                if not reserved:
                    raise RuntimeError(
                        "AI workflow budget exhausted or duplicate model call suppressed"
                    )
                settings = get_settings().llm
                from services.core.feature_flags import get_feature_flag_manager

                preference_memory_enabled = (
                    settings.enable_preference_memory
                    and await get_feature_flag_manager().is_enabled(
                        "enable_preference_memory",
                        tenant_id=tenant_id,
                        default=True,
                    )
                )
                saved_preferences = (
                    await db_get_user_preferences(user_id, tenant_id=tenant_id)
                    if preference_memory_enabled
                    else None
                )
                # Step 2 Implementation: Retrieve tenant hard-constraint policy and construct typed CurrentTripPreferences object
                tenant_policy = await db_get_tenant_policy(tenant_id=tenant_id)
                raw_trip_prefs: Any = data.get("trip_preferences")
                parsed_trip_prefs: dict[str, Any] = {}
                if isinstance(raw_trip_prefs, dict):
                    parsed_trip_prefs = raw_trip_prefs
                elif isinstance(raw_trip_prefs, str):
                    try:
                        val = json.loads(raw_trip_prefs)
                        if isinstance(val, dict):
                            parsed_trip_prefs = val
                    except (json.JSONDecodeError, TypeError, ValueError):
                        parsed_trip_prefs = {}
                typed_trip_preferences = CurrentTripPreferences.from_query(
                    query=clean_query,
                    extracted_params=parsed_trip_prefs,
                )
                with tracer.start_as_current_span("ai.context.resolve") as context_span:
                    context_span.set_attribute(
                        "ai.preference_memory.enabled", preference_memory_enabled
                    )
                    preference_context = resolve_preferences(
                        saved_preferences,
                        trip=typed_trip_preferences,
                        tenant_policy=tenant_policy,
                        relevant_fields={
                            "preferred_currency",
                            "preferred_pace",
                            "budget_tier",
                            "dietary_restrictions",
                            "preferred_airlines",
                            "preferred_hotel_chains",
                            "accessibility_needs",
                            "additional_preferences",
                        },
                        inferred_opt_in=bool(
                            (saved_preferences or {}).get("inferred_preferences_enabled", False)
                        ),
                    )
                    context_span.set_attribute(
                        "ai.preference.applied_count", len(preference_context.applied)
                    )
                    context_span.set_attribute(
                        "ai.preference.ignored_count", len(preference_context.ignored)
                    )
                    context_span.set_attribute(
                        "ai.preference.tenant_constraints_count",
                        len(preference_context.tenant_constraints),
                    )
                    context_span.set_attribute(
                        "ai.preference.typed_trip_applied",
                        bool(typed_trip_preferences.to_dict()),
                    )
                try:
                    generation_span = tracer.start_span("ai.generation")
                    generation_span.set_attribute("ai.task", "trip_plan_synthesis")
                    generation_span.set_attribute("ai.tenant_id", tenant_id)
                    generation_span.set_attribute("ai.user_id", str(user_id))
                    generation_span.set_attribute("ai.trip_id", str(trip_id))
                    generation_span.set_attribute("ai.correlation_id", correlation_id)
                    generation_span.set_attribute("ai.attempt_id", str(attempt_id or ""))
                    structured_result = await engine.synthesize_canonical(
                        user_query=clean_query,
                        tenant_id=tenant_id,
                        user_id=str(user_id),
                        tenant_policy=tenant_policy or {},
                        cache_control_no_cache=(
                            str(data.get("cache_control_no_cache", "false")).lower() == "true"
                        ),
                        evidence_by_domain={
                            "flight": clean_flights,
                            "hotel": clean_hotels,
                            "weather": clean_weather,
                            "destination": clean_dest,
                            "activities": clean_act,
                            "transport": clean_trans,
                            "requirements": clean_req,
                        },
                        provider_metadata=provider_results_metadata,
                        personalization_context={
                            "preferences": preference_context.values,
                            "weights": preference_context.weights or {},
                            "tenant_constraints": preference_context.tenant_constraints,
                        },
                    )
                except Exception as generation_error:
                    failed_llm = engine.last_result
                    from services.common.resilient_chain import calculate_cost_estimate

                    observed_cost = sum(
                        calculate_cost_estimate(
                            result.provider_name,
                            result.model_name,
                            result.token_usage.get("prompt_tokens", 0),
                            result.token_usage.get("completion_tokens", 0),
                        )
                        for result in engine.last_generation_results
                    )
                    await persist_generation_record(
                        {
                            "tenant_id": tenant_id,
                            "trip_id": trip_id,
                            "correlation_id": correlation_id,
                            "attempt_id": attempt_id,
                            "user_id": user_id,
                            "agent_id": "travelbrain.synthesis",
                            "agent_name": "synthesis",
                            "traceparent": traceparent,
                            "task_type": "itinerary_synthesis",
                            "task_name": "trip_plan_synthesis",
                            "generation_id": generation_id,
                            "prompt_id": engine.PROMPT_ID,
                            "prompt_version": engine.PROMPT_VERSION,
                            "output_schema_version": "1.0",
                            "validation_status": "FAILED",
                            "fallback_used": any(
                                d.get("outcome") == "failed"
                                for d in engine.last_generation_route_decisions
                            ),
                            "fallback_decisions": engine.last_generation_route_decisions,
                            "provider": failed_llm.provider_name if failed_llm else None,
                            "model": failed_llm.model_name if failed_llm else None,
                            "status": "FAILED",
                            "error_code": type(generation_error).__name__[:64],
                            "input_hash": hashlib.sha256(
                                (
                                    clean_query
                                    + cost_input
                                    + json.dumps(
                                        {
                                            "values": preference_context.values,
                                            "weights": preference_context.weights or {},
                                            "tenant_constraints": preference_context.tenant_constraints,
                                        },
                                        sort_keys=True,
                                        default=str,
                                    )
                                ).encode()
                            ).hexdigest(),
                            "prompt_tokens": sum(
                                result.token_usage.get("prompt_tokens", 0)
                                for result in engine.last_generation_results
                            ),
                            "completion_tokens": sum(
                                result.token_usage.get("completion_tokens", 0)
                                for result in engine.last_generation_results
                            ),
                            "total_tokens": sum(
                                result.token_usage.get("total_tokens", 0)
                                for result in engine.last_generation_results
                            ),
                            "cost_estimate": observed_cost,
                            "latency_ms": (time.perf_counter() - generation_started) * 1000,
                            "started_at": datetime.fromtimestamp(
                                time.time() - (time.perf_counter() - generation_started), UTC
                            ).isoformat(),
                            "completed_at": datetime.now(UTC).isoformat(),
                            "idempotency_key": (
                                f"{tenant_id}:{trip_id}:{attempt_id or correlation_id}:"
                                "synthesis_generation"
                            ),
                        }
                    )
                    await db_settle_ai_budget(tenant_id, reservation_key, observed_cost)
                    for call_index, result in enumerate(engine.last_generation_results):
                        await record_llm_usage(
                            tenant_id=tenant_id,
                            user_id=user_id,
                            correlation_id=correlation_id,
                            provider=result.provider_name,
                            model=result.model_name,
                            prompt_tokens=result.token_usage.get("prompt_tokens", 0),
                            completion_tokens=result.token_usage.get("completion_tokens", 0),
                            total_tokens=result.token_usage.get("total_tokens", 0),
                            latency_ms=result.latency_ms,
                            trip_id=trip_id,
                            attempt_id=attempt_id,
                            generation_id=generation_id,
                            event_id=data.get("event_id"),
                            agent_name="synthesis",
                            task_name="trip_plan_synthesis",
                            prompt_id=engine.PROMPT_ID,
                            prompt_version=engine.PROMPT_VERSION,
                            cache_status=result.cache_status,
                            cache_hit_tokens=result.prompt_cache_hit_tokens,
                            cache_ttl_seconds=result.cache_ttl_seconds,
                            cache_age_seconds=result.cache_age_seconds,
                            cache_scope=result.cache_scope,
                            idempotency_key=(
                                f"{tenant_id}:{trip_id}:{attempt_id or correlation_id}:"
                                f"synthesis_llm:{call_index}"
                            ),
                        )
                    raise
                from services.common.resilient_chain import calculate_cost_estimate

                observed_cost = sum(
                    calculate_cost_estimate(
                        result.provider_name,
                        result.model_name,
                        result.token_usage.get("prompt_tokens", 0),
                        result.token_usage.get("completion_tokens", 0),
                    )
                    for result in engine.last_generation_results
                )
                await db_settle_ai_budget(tenant_id, reservation_key, observed_cost)
                itinerary = structured_result.narrative
                final_response = structured_result.narrative
                structured_result.generation.personalization_applied = list(
                    preference_context.applied
                )
                structured_result.generation.personalization_ignored = list(
                    preference_context.ignored
                )
        workflow_mode = data.get("workflow_mode") or data.get("mode") or "full"
        target_day = (
            int(data["target_day"])
            if data.get("target_day") is not None and str(data.get("target_day")).isdigit()
            else None
        )
        target_section = data.get("target_section")
        preserve_user_edits = str(data.get("preserve_user_edits", "true")).lower() == "true"
        expected_version = (
            int(data["expected_version_number"])
            if data.get("expected_version_number") is not None
            and str(data.get("expected_version_number")).isdigit()
            else None
        )
        gen_items, gen_budgets = project_to_legacy(structured_result.structured_data)
        out_payload = SynthesisCompletedPayload(
            correlation_id=correlation_id,
            user_id=user_id,
            tenant_id=tenant_id,
            trip_id=trip_id,
            attempt_id=attempt_id,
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
            provider_results_metadata=provider_results_metadata,
            schema_version=structured_result.schema_version,
            structured_itinerary=structured_result.structured_data.model_dump(mode="json"),
            itinerary_validation=structured_result.validation.model_dump(mode="json"),
            llm_calls=structured_result.generation.repair_attempts + 1,
        )
        out_event = CloudEvent[SynthesisCompletedPayload](
            id=f"{correlation_id}:synthesis:{expected_version if expected_version is not None else 'base'}",
            source="/services/synthesis-service",
            type="com.travelbrain.synthesis.completed.v1",
            subject=correlation_id,
            traceparent=traceparent,
            data=out_payload,
        )
        last_llm = engine.last_result
        if engine.last_generation_results:
            with tracer.start_as_current_span("ai.persistence.llm_usage") as usage_span:
                usage_span.set_attribute("ai.tenant_id", tenant_id)
                usage_span.set_attribute("ai.trip_id", str(trip_id))
                usage_span.set_attribute("ai.correlation_id", correlation_id)
                usage_span.set_attribute("ai.attempt_id", str(attempt_id or ""))
                for call_index, result in enumerate(engine.last_generation_results):
                    await record_llm_usage(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        correlation_id=correlation_id,
                        provider=result.provider_name,
                        model=result.model_name,
                        prompt_tokens=result.token_usage.get("prompt_tokens", 0),
                        completion_tokens=result.token_usage.get("completion_tokens", 0),
                        total_tokens=result.token_usage.get("total_tokens", 0),
                        latency_ms=result.latency_ms,
                        trip_id=trip_id,
                        attempt_id=attempt_id,
                        generation_id=generation_id,
                        event_id=out_event.id,
                        agent_name="synthesis",
                        task_name="trip_plan_synthesis",
                        prompt_id=engine.PROMPT_ID,
                        prompt_version=engine.PROMPT_VERSION,
                        cache_status=result.cache_status,
                        cache_hit_tokens=result.prompt_cache_hit_tokens,
                        cache_ttl_seconds=result.cache_ttl_seconds,
                        cache_age_seconds=result.cache_age_seconds,
                        cache_scope=result.cache_scope,
                        idempotency_key=(
                            f"{tenant_id}:{trip_id}:{attempt_id or correlation_id}:"
                            f"synthesis_llm:{call_index}"
                        ),
                    )
        input_digest = hashlib.sha256(
            (
                f"{clean_query}\n{clean_flights}\n{clean_hotels}\n{clean_weather}\n"
                f"{clean_dest}\n{clean_act}\n{clean_trans}\n{clean_req}\n"
                + json.dumps(
                    {
                        "values": preference_context.values,
                        "weights": preference_context.weights or {},
                        "tenant_constraints": preference_context.tenant_constraints,
                    },
                    sort_keys=True,
                    default=str,
                )
            ).encode()
        ).hexdigest()
        output_digest = hashlib.sha256(
            (itinerary + "\n" + final_response).encode("utf-8")
        ).hexdigest()
        workflow_cancelled = await db_is_workflow_cancelled(tenant_id, correlation_id)
        workflow_current = await db_is_workflow_current(tenant_id, trip_id, correlation_id)
        generation_status = (
            "CANCELLED"
            if workflow_cancelled
            else ("COMPLETED" if workflow_current else "SUPERSEDED")
        )
        await persist_generation_record(
            {
                "tenant_id": tenant_id,
                "trip_id": trip_id,
                "correlation_id": correlation_id,
                "attempt_id": attempt_id,
                "event_id": out_event.id,
                "user_id": user_id,
                "traceparent": traceparent,
                "agent_id": "travelbrain.synthesis",
                "agent_name": "synthesis",
                "task_type": "itinerary_synthesis",
                "task_name": "trip_plan_synthesis",
                "generation_id": generation_id,
                "prompt_id": engine.PROMPT_ID,
                "prompt_version": engine.PROMPT_VERSION,
                "output_schema_version": structured_result.schema_version,
                "validation_status": "VALID" if structured_result.validation.valid else "INVALID",
                "fallback_used": any(
                    d.get("outcome") == "failed" for d in engine.last_generation_route_decisions
                ),
                "fallback_decisions": engine.last_generation_route_decisions,
                "provider": last_llm.provider_name if last_llm else None,
                "model": last_llm.model_name if last_llm else None,
                "status": generation_status,
                "input_hash": input_digest,
                "output_hash": output_digest,
                "prompt_tokens": sum(
                    result.token_usage.get("prompt_tokens", 0)
                    for result in engine.last_generation_results
                ),
                "completion_tokens": sum(
                    result.token_usage.get("completion_tokens", 0)
                    for result in engine.last_generation_results
                ),
                "total_tokens": sum(
                    result.token_usage.get("total_tokens", 0)
                    for result in engine.last_generation_results
                ),
                "cost_estimate": observed_cost,
                "started_at": structured_result.generation.generated_at.isoformat(),
                "latency_ms": (time.perf_counter() - generation_started) * 1000,
                "idempotency_key": (
                    f"{tenant_id}:{trip_id}:{attempt_id or correlation_id}:synthesis_generation"
                ),
                "completed_at": out_payload.completed_at,
            }
        )
        if workflow_cancelled:
            logger.warning(
                f"Workflow {correlation_id} cancelled before publishing synthesis; dropping."
            )
            return
        if not workflow_current:
            logger.warning(
                f"Workflow {correlation_id} no longer current before publishing synthesis; dropping."
            )
            return
        with tracer.start_as_current_span("ai.persistence.synthesis_completion") as persist_span:
            persist_span.set_attribute("ai.tenant_id", tenant_id)
            persist_span.set_attribute("ai.trip_id", str(trip_id))
            persist_span.set_attribute("ai.correlation_id", correlation_id)
            persist_span.set_attribute("ai.attempt_id", str(attempt_id or ""))
            persist_span.set_attribute("messaging.event_id", out_event.id)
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
            logger.error(f"Synthesis task failed for '{correlation_id}': {t.exception()}")

    task.add_done_callback(_on_done)


@traced_event_handler("ai.synthesis.planning_event")
async def handle_planning_initiated(event: CloudEvent[Any]) -> None:
    data = event.data if isinstance(event.data, dict) else event.data.model_dump()
    cid = data.get("correlation_id")
    tenant_id = data.get("tenant_id")
    trip_id = data.get("trip_id")
    if not cid or not tenant_id or not str(tenant_id).strip() or not trip_id:
        raise ValueError("Planning event is missing correlation_id, tenant_id, or trip_id")
    tenant_id = str(tenant_id).strip()
    set_log_context(correlation_id=cid, tenant_id=tenant_id)
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        return
    if await db_is_workflow_cancelled(tenant_id, cid) or not await db_is_workflow_current(
        tenant_id, trip_id, cid
    ):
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
            cache_control_no_cache=(
                str(data.get("cache_control_no_cache", "false")).lower() == "true"
            ),
            expected_version_number=data.get("expected_version_number"),
            requested_domains=req_domains,
            attempt_id=data.get("attempt_id"),
        )
        claimed = await barrier_sm.try_claim_synthesis(cid, tenant_id=tenant_id)
        if claimed:
            _spawn_synthesis_task(cid, tenant_id=tenant_id, traceparent=event.traceparent)
    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


@traced_event_handler("ai.synthesis.agent_result")
async def handle_agent_completed(event: CloudEvent[Any], domain: str) -> None:
    data = event.data if isinstance(event.data, dict) else event.data.model_dump()
    cid = data.get("correlation_id")
    tenant_id = data.get("tenant_id")
    trip_id = data.get("trip_id")
    if not cid or not tenant_id or not str(tenant_id).strip() or not trip_id:
        raise ValueError("Domain result event is missing correlation_id, tenant_id, or trip_id")
    tenant_id = str(tenant_id).strip()
    set_log_context(correlation_id=cid, tenant_id=tenant_id)
    if event.id and await db_is_event_processed(tenant_id, event.id, CONSUMER_GROUP):
        return
    if await db_is_workflow_cancelled(tenant_id, cid) or not await db_is_workflow_current(
        tenant_id, trip_id, cid
    ):
        if event.id:
            await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)
        return
    if barrier_sm:
        provider_meta = data.get("provider_metadata")
        if not isinstance(provider_meta, dict):
            provider_meta = {}
        provider_failed = data.get("success") is False or bool(data.get("error"))
        provider_result = ProviderResult(
            text=str(data.get("results") or ""),
            source=str(data.get("source") or "unknown"),
            degraded=bool(data.get("degraded", False)) or provider_failed,
            provider_id=data.get("provider_id") or provider_meta.get("provider_id"),
            provider_name=provider_meta.get("provider_name"),
            fetched_at=data.get("fetched_at") or provider_meta.get("fetched_at"),
            expires_at=data.get("expires_at") or provider_meta.get("expires_at"),
            is_stale=bool(data.get("is_stale", False)),
            is_estimate=bool(data.get("is_estimate", False)),
            latency_ms=float(data.get("latency_ms") or provider_meta.get("latency_ms") or 0.0),
            quality_score=float(
                data.get("quality_score") or provider_meta.get("quality_score") or 1.0
            ),
            structured_data=data.get("structured_data")
            if isinstance(data.get("structured_data"), dict)
            else None,
        )
        quality_evaluation = ProviderQualityEvaluator.evaluate(provider_result, domain)
        reported_status = str(provider_meta.get("status") or "").upper()
        domain_degraded = (
            bool(data.get("degraded", False))
            or provider_failed
            or provider_result.is_stale
            or provider_result.is_estimate
            or reported_status in {"FALLBACK", "STALE", "ESTIMATED", "UNAVAILABLE", "ERROR"}
        )
        provider_metadata = {
            **provider_meta,
            "provider_id": data.get("provider_id") or provider_meta.get("provider_id"),
            "provider_name": provider_meta.get("provider_name") or data.get("source"),
            "source": data.get("source"),
            "status": (
                "ERROR"
                if provider_failed
                else "STALE"
                if provider_result.is_stale
                else "ESTIMATED"
                if provider_result.is_estimate
                else "FALLBACK"
                if bool(data.get("degraded", False))
                else reported_status or ("CACHED" if data.get("cached") else "LIVE")
            ),
            "degraded": domain_degraded,
            "fetched_at": data.get("fetched_at") or provider_meta.get("fetched_at"),
            "expires_at": data.get("expires_at") or provider_meta.get("expires_at"),
            "is_stale": bool(data.get("is_stale", False)),
            "is_estimate": bool(data.get("is_estimate", False)),
            "latency_ms": data.get("latency_ms")
            if data.get("latency_ms") is not None
            else provider_meta.get("latency_ms"),
            "quality_score": quality_evaluation.overall_score,
            "quality_components": {
                key: component.model_dump(mode="json")
                for key, component in quality_evaluation.component_scores.items()
            },
            "quality_reason_codes": [
                component.reason_code for component in quality_evaluation.component_scores.values()
            ],
            "raw_payload_hash": data.get("payload_hash") or provider_meta.get("raw_payload_hash"),
            "source_url": provider_meta.get("source_url"),
            "retry_count": provider_meta.get("retry_count", 0),
            "operation": provider_meta.get("operation", "search"),
            "attempt_id": data.get("attempt_id"),
            "event_id": event.id,
            "schema_version": provider_meta.get("schema_version", "1.0"),
            "idempotency_key": hashlib.sha256(
                f"{tenant_id}:{event.id or cid}:{domain}".encode()
            ).hexdigest(),
        }
        has_provider_identity = bool(
            provider_metadata.get("provider_id")
            or provider_metadata.get("provider_name")
            or (provider_metadata.get("source") not in (None, "error", "unknown"))
        )
        if has_provider_identity:
            stable_key = provider_metadata["idempotency_key"]
            provenance_id = await persist_attributed_record(
                "ai.persistence.provider_provenance",
                db_record_provider_provenance,
                {
                    "trip_id": trip_id,
                    "tenant_id": tenant_id,
                    "correlation_id": cid,
                    "attempt_id": provider_metadata.get("attempt_id"),
                    "event_id": event.id,
                    "provider_id": provider_metadata.get("provider_id"),
                    "provider_name": provider_metadata.get("provider_name")
                    or provider_metadata.get("source")
                    or "unknown",
                    "domain": domain,
                    "fetch_status": provider_metadata.get("status", "unknown"),
                    "latency_ms": provider_metadata.get("latency_ms"),
                    "raw_payload_hash": provider_metadata.get("raw_payload_hash"),
                    "fetched_at": provider_metadata.get("fetched_at"),
                    "expires_at": provider_metadata.get("expires_at"),
                    "source_url": provider_metadata.get("source_url"),
                    "metadata": provider_metadata,
                    "idempotency_key": stable_key,
                },
            )
            provider_metadata["provenance_id"] = provenance_id
            usage_id = await persist_attributed_record(
                "ai.persistence.provider_usage",
                db_record_provider_usage,
                {
                    "tenant_id": tenant_id,
                    "trip_id": trip_id,
                    "correlation_id": cid,
                    "attempt_id": provider_metadata.get("attempt_id"),
                    "event_id": event.id,
                    "provider_id": provider_metadata.get("provider_id") or "unknown",
                    "provider_name": provider_metadata.get("provider_name")
                    or provider_metadata.get("source"),
                    "domain": domain,
                    "operation": provider_metadata.get("operation", "search"),
                    "outcome": provider_metadata.get("status", "unknown"),
                    "latency_ms": provider_metadata.get("latency_ms"),
                    "retry_count": provider_metadata.get("retry_count", 0),
                    "pricing_model": provider_metadata.get("pricing_model", "unknown"),
                    "estimated_cost": provider_metadata.get("estimated_cost"),
                    "actual_cost": provider_metadata.get("actual_cost"),
                    "currency": provider_metadata.get("currency"),
                    "quality_score": provider_metadata.get("quality_score"),
                    "fetched_at": provider_metadata.get("fetched_at"),
                    "expires_at": provider_metadata.get("expires_at"),
                    "idempotency_key": stable_key,
                },
            )
            await persist_attributed_record(
                "ai.persistence.provider_quality",
                db_record_provider_quality_observation,
                {
                    "tenant_id": tenant_id,
                    "trip_id": trip_id,
                    "usage_id": usage_id,
                    "provider_id": provider_metadata.get("provider_id") or "unknown",
                    "domain": domain,
                    "operation": provider_metadata.get("operation", "search"),
                    "total_score": provider_metadata.get("quality_score", 0.0),
                    "component_scores": provider_metadata.get("quality_components", {}),
                    "reason_codes": provider_metadata.get("quality_reason_codes", []),
                    "evidence_refs": [provider_metadata.get("source_url")]
                    if provider_metadata.get("source_url")
                    else [],
                    "schema_version": provider_metadata.get("schema_version", "1.0"),
                    "idempotency_key": f"{stable_key}:quality",
                },
            )
        await barrier_sm.record_agent_result(
            correlation_id=cid,
            domain=domain,
            results=data.get("results", ""),
            source=data.get("source", "unknown"),
            degraded=domain_degraded,
            tenant_id=tenant_id,
            provider_metadata=provider_metadata,
        )
        claimed = await barrier_sm.try_claim_synthesis(cid, tenant_id=tenant_id)
        if claimed:
            _spawn_synthesis_task(cid, tenant_id=tenant_id, traceparent=event.traceparent)
    if event.id:
        await db_mark_event_processed(tenant_id, event.id, CONSUMER_GROUP)


async def handle_semantic_cache_invalidation(event: CloudEvent[Any]) -> None:
    """Dispatch durable platform invalidation events to the tenant-scoped cache consumer."""
    event_data = event.data
    if hasattr(event_data, "model_dump"):
        event_data = event_data.model_dump()
    if not isinstance(event_data, dict):
        raise TypeError("Semantic cache invalidation event data must be an object")
    payload = dict(event_data)
    if not payload.get("tenant_id") and event.tenant_id != "default":
        payload["tenant_id"] = event.tenant_id
    await cache_invalidation_consumer.handle_event(event.type, payload)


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


async def semantic_cache_acceptance_loop() -> None:
    """Run the rolling 14-day acceptance gate every six hours; never auto-enable serving."""
    while not stop_event.is_set():
        try:
            result = await evaluate_semantic_cache_acceptance()
            logger.info("Semantic-cache 14-day acceptance evaluation: %s", result)
        except Exception:
            logger.exception("Semantic-cache acceptance evaluation failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=6 * 60 * 60)
        except TimeoutError:
            continue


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
    acceptance_task = asyncio.create_task(semantic_cache_acceptance_loop())
    try:
        await asyncio.gather(
            event_bus.consume(
                CACHE_INVALIDATION_STREAM,
                "cg-semantic-cache-invalidation",
                f"{CONSUMER_NAME}-cache-invalidation",
                handle_semantic_cache_invalidation,
                stop_event=stop_event,
            ),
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
        acceptance_task.cancel()
        await event_bus.close()
        logger.info("Synthesis worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
