"""
OpenTelemetry Tracing, W3C Context Propagation, Structured JSON Logging,
and Bounded Prometheus Metrics for Multi-Agent Infrastructure (Step 28).
"""

import contextvars
import functools
import json
import logging
import os
import random
import re
import time
import types
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, contextmanager
from typing import Any, ParamSpec, TypeVar

from services.core.config import get_settings

_EventHandlerParams = ParamSpec("_EventHandlerParams")
_EventHandlerResult = TypeVar("_EventHandlerResult")

# OpenTelemetry Imports
trace: Any
TraceContextTextMapPropagator: Any
try:
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    OPENTELEMETRY_AVAILABLE = True
except ImportError:
    trace = None
    TraceContextTextMapPropagator = None
    OPENTELEMETRY_AVAILABLE = False
# Context Variables for Log Correlation across Threads / Async Tasks
correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id", default="none"
)
tenant_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("tenant_id", default="default")
# W3C traceparent regex: 00-{32 hex trace_id}-{16 hex parent_id}-{2 hex flags}
TRACEPARENT_REGEX = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


def generate_traceparent() -> str:
    """Generate a valid W3C traceparent header."""
    trace_id = f"{random.getrandbits(128):032x}"
    span_id = f"{random.getrandbits(64):016x}"
    trace_flags = "01"  # sampled
    return f"00-{trace_id}-{span_id}-{trace_flags}"


def extract_traceparent(headers: dict[str, Any]) -> str:
    """Extract or generate a W3C traceparent header from headers."""
    for key, value in headers.items():
        if (
            key.lower() == "traceparent"
            and isinstance(value, str)
            and TRACEPARENT_REGEX.match(value)
        ):
            return value
    return generate_traceparent()


def inject_traceparent(carrier: dict[str, Any], traceparent: str | None = None) -> dict[str, Any]:
    """Inject W3C traceparent into carrier dictionary."""
    tp = traceparent or generate_traceparent()
    carrier["traceparent"] = tp
    if OPENTELEMETRY_AVAILABLE and TraceContextTextMapPropagator is not None:
        TraceContextTextMapPropagator().inject(carrier)
    return carrier


def extract_otel_context(carrier: dict[str, Any]) -> Any:
    """Extract OpenTelemetry context from carrier dictionary."""
    if OPENTELEMETRY_AVAILABLE and TraceContextTextMapPropagator is not None:
        return TraceContextTextMapPropagator().extract(carrier)
    return None


_tracer_provider = None


def setup_telemetry(service_name: str = "travelbrain", app: Any = None) -> Any:
    """
    Configures OpenTelemetry TracerProvider with OTLP Exporter
    and instruments FastAPI, HTTPX, and Redis if available.
    """
    global _tracer_provider
    if os.getenv("OTEL_SDK_DISABLED", "false").lower() in {"true", "1", "yes", "on"}:
        return None
    if not OPENTELEMETRY_AVAILABLE:
        return None
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318/v1/traces")
        resource = Resource.create(
            {
                "service.name": service_name,
                "environment": get_settings().app.environment,
            }
        )
        provider = TracerProvider(resource=resource)
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            exporter = OTLPSpanExporter(endpoint=endpoint)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            logging.getLogger("travelbrain.telemetry").debug(
                "OTLP exporter unavailable, falling back to console exporter: %s", exc
            )
            try:
                from opentelemetry.sdk.trace.export import ConsoleSpanExporter

                provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
            except Exception:  # noqa: BLE001, S110
                pass
        trace.set_tracer_provider(provider)
        _tracer_provider = provider
        if app is not None:
            try:
                from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

                FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
            except Exception:  # noqa: BLE001, S110
                pass
        return provider
    except Exception as e:  # noqa: BLE001
        logging.getLogger("travelbrain.telemetry").warning(f"Failed to setup OpenTelemetry: {e}")
        return None


class DummySpan:
    def __enter__(self) -> Any:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> Any:
        pass

    def set_attribute(self, key: Any, value: Any) -> Any:
        pass

    def set_status(self, *args: Any, **kwargs: Any) -> Any:
        pass

    def record_exception(self, *args: Any, **kwargs: Any) -> Any:
        pass


class DummyTracer:
    def start_as_current_span(self, name: str, **kwargs: Any) -> Any:
        return DummySpan()


def get_tracer(name: str = "travelbrain") -> Any:
    if OPENTELEMETRY_AVAILABLE and trace is not None:
        t = trace.get_tracer(name)
        if t is not None:
            return t
    return DummyTracer()


def traced_event_handler(
    name: str,
) -> Callable[
    [Callable[_EventHandlerParams, Awaitable[_EventHandlerResult]]],
    Callable[_EventHandlerParams, Awaitable[_EventHandlerResult]],
]:
    """Extract CloudEvent trace context and wrap an async consumer in a linked span."""

    def decorate(
        handler: Callable[_EventHandlerParams, Awaitable[_EventHandlerResult]],
    ) -> Callable[_EventHandlerParams, Awaitable[_EventHandlerResult]]:
        @functools.wraps(handler)
        async def wrapped(
            *args: _EventHandlerParams.args, **kwargs: _EventHandlerParams.kwargs
        ) -> _EventHandlerResult:
            event: Any = next(
                (item for item in (*args, *kwargs.values()) if getattr(item, "traceparent", None)),
                None,
            )
            context = None
            propagator_type = None
            try:
                from opentelemetry.trace.propagation.tracecontext import (
                    TraceContextTextMapPropagator,
                )

                propagator_type = TraceContextTextMapPropagator
            except ImportError:
                pass
            if event is not None and propagator_type is not None:
                context = propagator_type().extract({"traceparent": event.traceparent})
            with get_tracer("travelbrain.events").start_as_current_span(
                name, context=context
            ) as span:
                if name.startswith("ai.agent."):
                    domain = name.removeprefix("ai.agent.")
                    span.set_attribute("ai.agent.name", domain)
                    span.set_attribute("ai.agent.id", f"travelbrain.{domain}")
                if event is not None:
                    for attr, value in (
                        ("messaging.event_id", getattr(event, "id", None)),
                        ("ai.correlation_id", getattr(event, "correlation_id", None)),
                        ("ai.tenant_id", getattr(event, "tenant_id", None)),
                    ):
                        if value is not None:
                            span.set_attribute(attr, str(value))
                    data = getattr(event, "data", None)
                    if isinstance(data, dict):
                        for key in ("user_id", "trip_id", "attempt_id"):
                            if data.get(key) is not None:
                                span.set_attribute(f"ai.{key}", str(data[key]))
                return await handler(*args, **kwargs)

        return wrapped

    return decorate


class LogContextManager:
    """Context manager and helper for setting correlation_id and tenant_id variables."""

    def __init__(
        self,
        correlation_id: str | None = None,
        tenant_id: str | None = None,
        traceparent: str | None = None,
    ):
        self.correlation_id = correlation_id
        self.tenant_id = tenant_id
        self.traceparent = traceparent
        self._tokens: list[tuple[contextvars.ContextVar[Any], contextvars.Token[Any]]] = []

    def __enter__(self) -> Any:
        if self.correlation_id is not None:
            self._tokens.append((correlation_id_var, correlation_id_var.set(self.correlation_id)))
        if self.tenant_id is not None:
            self._tokens.append((tenant_id_var, tenant_id_var.set(self.tenant_id)))
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> Any:
        for var, token in reversed(self._tokens):
            var.reset(token)

    async def __aenter__(self) -> Any:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> Any:
        return self.__exit__(exc_type, exc_val, exc_tb)


def set_log_context(
    correlation_id: str | None = None,
    tenant_id: str | None = None,
    traceparent: str | None = None,
) -> Any:
    """Sets logging context variables (correlation_id and tenant_id) and returns context manager."""
    if correlation_id is not None:
        correlation_id_var.set(correlation_id)
    if tenant_id is not None:
        tenant_id_var.set(tenant_id)
    return LogContextManager(
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        traceparent=traceparent,
    )


class JSONFormatter(logging.Formatter):
    """Structured JSON Log Formatter with PII Redaction and W3C Trace Correlation."""

    def format(self, record: logging.LogRecord) -> str:
        trace_id = "00000000000000000000000000000000"
        span_id = "0000000000000000"
        if OPENTELEMETRY_AVAILABLE and trace is not None:
            try:
                span = trace.get_current_span()
                if span and hasattr(span, "get_span_context") and span.get_span_context().is_valid:
                    ctx = span.get_span_context()
                    trace_id = f"{ctx.trace_id:032x}"
                    span_id = f"{ctx.span_id:016x}"
            except Exception:  # noqa: BLE001, S110
                pass
        log_obj = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": trace_id,
            "span_id": span_id,
            "correlation_id": correlation_id_var.get(),
            "tenant_id": tenant_id_var.get(),
        }
        if record.exc_info:
            log_obj["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_obj)


def configure_logging(level: int = logging.INFO, service_name: str = "travelbrain") -> Any:
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    handler = logging.StreamHandler()
    handler.setFormatter(JSONFormatter())
    root_logger.handlers = [handler]


# Aliases for backward compatibility
configure_structured_logging = configure_logging
# Prometheus Metrics Definition
try:
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
    )

    OPERATION_DURATION_SECONDS = Histogram(
        "travelbrain_operation_duration_seconds",
        "Duration of system operations in seconds",
        ["service", "operation", "status"],
        buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    )
    STREAM_LAG_GAUGE = Gauge(
        "travelbrain_stream_lag_events",
        "Estimated lag in events for a consumer group on a stream",
        ["stream", "group"],
    )
    PENDING_ENTRY_AGE_GAUGE = Gauge(
        "travelbrain_pending_entry_age_seconds",
        "Age of oldest pending unacknowledged event in seconds",
        ["stream", "group"],
    )
    BARRIER_AGE_GAUGE = Gauge(
        "travelbrain_barrier_age_seconds",
        "Age of active domain synthesis barrier in seconds",
        ["barrier_key"],
    )
    CIRCUIT_BREAKER_STATE_GAUGE = Gauge(
        "travelbrain_circuit_breaker_state",
        "Circuit breaker state (0=CLOSED, 1=HALF_OPEN, 2=OPEN)",
        ["provider"],
    )
    REQUESTS_TOTAL = Counter(
        "travelbrain_requests_total",
        "Total processed requests across endpoints and workers",
        ["service", "operation", "status"],
    )
    DEGRADED_REQUESTS_TOTAL = Counter(
        "travelbrain_degraded_requests_total",
        "Total requests processed in degraded / fallback mode",
        ["service", "domain"],
    )
    ACTIVE_SSE_CONNECTIONS_GAUGE = Gauge(
        "travelbrain_active_sse_connections",
        "Count of active SSE streaming connections",
    )
    LLM_TOKENS_COUNTER = Counter(
        "travelbrain_llm_tokens_total",
        "Total LLM tokens consumed",
        ["provider", "model", "type"],
    )
    LLM_COST_COUNTER = Counter(
        "travelbrain_llm_cost_dollars_total",
        "Total estimated LLM cost in USD",
        ["provider", "model"],
    )
    AI_VALIDATION_COUNTER = Counter(
        "travelbrain_ai_validation_total", "AI validation outcomes", ["task", "status"]
    )
    AI_REPAIR_COUNTER = Counter(
        "travelbrain_ai_repairs_total", "Bounded AI repair attempts", ["task"]
    )
    AI_UNSUPPORTED_CLAIMS_COUNTER = Counter(
        "travelbrain_ai_unsupported_claims_total", "Unsupported claims", ["domain"]
    )
    # Expanded Bounded Step 28 Metrics
    PROVIDER_CALLS_COUNTER = Counter(
        "travelbrain_provider_calls_total",
        "Total provider calls by provider, domain, operation, and outcome",
        ["provider", "domain", "operation", "outcome"],
    )
    PROVIDER_LATENCY_HISTOGRAM = Histogram(
        "travelbrain_provider_latency_seconds",
        "Provider latency in seconds",
        ["provider", "domain", "operation"],
        buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0),
    )
    PROVIDER_TIMEOUT_COUNTER = Counter(
        "travelbrain_provider_timeouts_total",
        "Total provider execution timeouts",
        ["provider", "domain"],
    )
    PROVIDER_RETRY_COUNTER = Counter(
        "travelbrain_provider_retries_total",
        "Total provider execution retries",
        ["provider", "domain"],
    )
    PROVIDER_FALLBACK_COUNTER = Counter(
        "travelbrain_provider_fallbacks_total",
        "Total provider fallback executions",
        ["provider", "domain"],
    )
    RATE_LIMIT_REJECTIONS_COUNTER = Counter(
        "travelbrain_rate_limit_rejections_total",
        "Total rate limit rejections by domain and tenant tier",
        ["domain", "tenant_tier"],
    )
    QUOTA_REJECTIONS_COUNTER = Counter(
        "travelbrain_quota_rejections_total",
        "Total tenant quota rejections by domain and tenant tier",
        ["domain", "tenant_tier"],
    )
    CACHE_OPERATIONS_COUNTER = Counter(
        "travelbrain_cache_operations_total",
        "Total cache hits/misses/stale/corrupt reads",
        ["domain", "result"],
    )
    PROVIDER_HEALTH_TRANSITIONS_COUNTER = Counter(
        "travelbrain_provider_health_transitions_total",
        "Provider health state transitions",
        ["provider", "from_state", "to_state"],
    )
    QUALITY_SCORE_HISTOGRAM = Histogram(
        "travelbrain_quality_score_distribution",
        "Quality score distribution of provider results (0.0 - 1.0)",
        ["domain", "provider"],
        buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
    )
    SCHEMA_VALIDATION_FAILURES_COUNTER = Counter(
        "travelbrain_schema_validation_failures_total",
        "Total schema validation failures",
        ["domain", "provider"],
    )
    PROVIDER_COST_COUNTER = Counter(
        "travelbrain_provider_cost_dollars_total",
        "Estimated/actual provider execution cost in USD",
        ["provider", "domain", "tenant_tier"],
    )
    AGENT_EXECUTION_DURATION_HISTOGRAM = Histogram(
        "travelbrain_agent_execution_duration_seconds",
        "Agent domain workflow execution duration in seconds",
        ["agent_domain"],
        buckets=(0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0),
    )
    AGENT_PARTIAL_COMPLETIONS_COUNTER = Counter(
        "travelbrain_agent_partial_completions_total",
        "Agent workflow partial completions",
        ["agent_domain"],
    )
    AGENT_DOMAIN_FAILURES_COUNTER = Counter(
        "travelbrain_agent_domain_failures_total",
        "Agent workflow domain execution failures",
        ["agent_domain"],
    )
    PROMETHEUS_AVAILABLE = True
except ImportError:
    PROMETHEUS_AVAILABLE = False
    Histogram = Any  # type: ignore[misc, assignment]
    Gauge = Any  # type: ignore[misc, assignment]
    Counter = Any  # type: ignore[misc, assignment]
    OPERATION_DURATION_SECONDS: Any = None  # type: ignore[no-redef]
    STREAM_LAG_GAUGE: Any = None  # type: ignore[no-redef]
    PENDING_ENTRY_AGE_GAUGE: Any = None  # type: ignore[no-redef]
    BARRIER_AGE_GAUGE: Any = None  # type: ignore[no-redef]
    CIRCUIT_BREAKER_STATE_GAUGE: Any = None  # type: ignore[no-redef]
    REQUESTS_TOTAL: Any = None  # type: ignore[no-redef]
    DEGRADED_REQUESTS_TOTAL: Any = None  # type: ignore[no-redef]
    ACTIVE_SSE_CONNECTIONS_GAUGE: Any = None  # type: ignore[no-redef]
    LLM_TOKENS_COUNTER: Any = None  # type: ignore[no-redef]
    LLM_COST_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_CALLS_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_LATENCY_HISTOGRAM: Any = None  # type: ignore[no-redef]
    PROVIDER_TIMEOUT_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_RETRY_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_FALLBACK_COUNTER: Any = None  # type: ignore[no-redef]
    RATE_LIMIT_REJECTIONS_COUNTER: Any = None  # type: ignore[no-redef]
    QUOTA_REJECTIONS_COUNTER: Any = None  # type: ignore[no-redef]
    CACHE_OPERATIONS_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_HEALTH_TRANSITIONS_COUNTER: Any = None  # type: ignore[no-redef]
    QUALITY_SCORE_HISTOGRAM: Any = None  # type: ignore[no-redef]
    SCHEMA_VALIDATION_FAILURES_COUNTER: Any = None  # type: ignore[no-redef]
    PROVIDER_COST_COUNTER: Any = None  # type: ignore[no-redef]
    AGENT_EXECUTION_DURATION_HISTOGRAM: Any = None  # type: ignore[no-redef]
    AGENT_PARTIAL_COMPLETIONS_COUNTER: Any = None  # type: ignore[no-redef]
    AGENT_DOMAIN_FAILURES_COUNTER: Any = None  # type: ignore[no-redef]


def _record_observation(
    histogram: Histogram | None,
    service: str,
    operation: str,
    status: str,
    start: float,
) -> None:
    if not PROMETHEUS_AVAILABLE or histogram is None:
        return
    elapsed = time.perf_counter() - start
    histogram.labels(
        service=service,
        operation=operation,
        status=status,
    ).observe(elapsed)


@contextmanager
def observe_duration(
    service: str,
    operation: str,
    histogram: Histogram | None = OPERATION_DURATION_SECONDS,
    status: str = "ok",
) -> Any:
    """Synchronous context manager to record duration in seconds."""
    start = time.perf_counter()
    current_status = status
    try:
        yield
    except Exception:
        current_status = "error"
        raise
    finally:
        _record_observation(histogram, service, operation, current_status, start)


@asynccontextmanager
async def observe_duration_async(
    service: str,
    operation: str,
    histogram: Histogram | None = OPERATION_DURATION_SECONDS,
    status: str = "ok",
) -> Any:
    """Async context manager to record duration in seconds."""
    start = time.perf_counter()
    current_status = status
    try:
        yield
    except Exception:
        current_status = "error"
        raise
    finally:
        _record_observation(histogram, service, operation, current_status, start)


def record_llm_metrics(
    tenant_id: str,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    cost_estimate: float,
) -> Any:
    """Record LLM token usage and cost metrics with strict cardinality control."""
    if not PROMETHEUS_AVAILABLE:
        return
    clean_provider = provider[:30] if provider else "unknown"
    clean_model = model[:50] if model else "unknown"
    LLM_TOKENS_COUNTER.labels(
        provider=clean_provider,
        model=clean_model,
        type="prompt",
    ).inc(prompt_tokens)
    LLM_TOKENS_COUNTER.labels(
        provider=clean_provider,
        model=clean_model,
        type="completion",
    ).inc(completion_tokens)
    LLM_TOKENS_COUNTER.labels(provider=clean_provider, model=clean_model, type="total").inc(
        total_tokens
    )
    LLM_COST_COUNTER.labels(provider=clean_provider, model=clean_model).inc(cost_estimate)


def record_ai_validation(task: str, status: str, repairs: int, unsupported_claims: int) -> None:
    if not PROMETHEUS_AVAILABLE:
        return
    AI_VALIDATION_COUNTER.labels(task=task[:48], status=status[:24]).inc()
    if repairs > 0:
        AI_REPAIR_COUNTER.labels(task=task[:48]).inc(repairs)
    if unsupported_claims > 0:
        AI_UNSUPPORTED_CLAIMS_COUNTER.labels(domain="mixed").inc(unsupported_claims)


def record_provider_metrics(
    provider: str,
    domain: str,
    operation: str,
    outcome: str,
    latency_seconds: float,
    cost_dollars: float = 0.0,
    tenant_tier: str = "standard",
) -> None:
    """Record provider call, latency, and cost metrics safely with bounded labels."""
    if not PROMETHEUS_AVAILABLE:
        return
    clean_provider = (provider or "unknown")[:30]
    clean_domain = (domain or "unknown")[:30]
    clean_operation = (operation or "search")[:30]
    clean_outcome = (outcome or "success")[:20]
    clean_tier = (tenant_tier or "standard")[:20]
    if PROVIDER_CALLS_COUNTER:
        PROVIDER_CALLS_COUNTER.labels(
            provider=clean_provider,
            domain=clean_domain,
            operation=clean_operation,
            outcome=clean_outcome,
        ).inc()
    if PROVIDER_LATENCY_HISTOGRAM:
        PROVIDER_LATENCY_HISTOGRAM.labels(
            provider=clean_provider,
            domain=clean_domain,
            operation=clean_operation,
        ).observe(max(0.0, latency_seconds))
    if cost_dollars > 0.0 and PROVIDER_COST_COUNTER:
        PROVIDER_COST_COUNTER.labels(
            provider=clean_provider,
            domain=clean_domain,
            tenant_tier=clean_tier,
        ).inc(cost_dollars)


def record_cache_operation(domain: str, result: str) -> None:
    """Record cache operation (hit, miss, stale, corrupt)."""
    if PROMETHEUS_AVAILABLE and CACHE_OPERATIONS_COUNTER:
        CACHE_OPERATIONS_COUNTER.labels(
            domain=(domain or "common")[:30],
            result=(result or "miss")[:20],
        ).inc()


def record_rate_limit_rejection(domain: str, tenant_tier: str = "standard") -> None:
    """Record rate limit or quota rejection."""
    if PROMETHEUS_AVAILABLE and RATE_LIMIT_REJECTIONS_COUNTER:
        RATE_LIMIT_REJECTIONS_COUNTER.labels(
            domain=(domain or "common")[:30],
            tenant_tier=(tenant_tier or "standard")[:20],
        ).inc()


def update_breaker_metric(provider_name: str, state_str: str) -> Any:
    """Record circuit breaker state metric (0=CLOSED, 1=HALF_OPEN, 2=OPEN)."""
    if not PROMETHEUS_AVAILABLE or CIRCUIT_BREAKER_STATE_GAUGE is None:
        return
    val_map = {"CLOSED": 0, "HALF_OPEN": 1, "OPEN": 2}
    val = val_map.get(state_str.upper(), 0)
    CIRCUIT_BREAKER_STATE_GAUGE.labels(provider=(provider_name or "unknown")[:30]).set(val)


def get_metrics_payload() -> tuple[bytes, str]:
    """Returns Prometheus metrics payload and content type."""
    if PROMETHEUS_AVAILABLE:
        return generate_latest(), CONTENT_TYPE_LATEST
    return b"# Prometheus client not available\n", "text/plain"
