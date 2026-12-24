"""
Centralized Provider Execution Engine, Resilience Orchestrator, Deadline Budgeting, and Error Classification (Step 4 & Step 3 Boundary Enforcements).
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from enum import Enum
from typing import Any

import httpx
from pydantic import BaseModel, Field

from services.common.providers.contracts import ProviderContext
from services.common.providers.exceptions import (
    ProviderCapabilityUnsupportedError,
    ProviderCredentialError,
    ProviderExecutionError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from services.common.providers.selection import (
    SelectionDiagnostics,
    SelectionEngine,
    global_selection_engine,
)
from services.common.resilience import CircuitBreaker, parse_retry_after
from services.common.schemas import ProviderResult
from services.common.telemetry import get_tracer

logger = logging.getLogger("travelbrain.providers.execution")
tracer = get_tracer("travelbrain.agent_execution")


class ErrorClassification(str, Enum):
    """Classification of provider errors for targeted retry vs fast-fail decisions (Step 4)."""

    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    AUTH_ERROR = "AUTH_ERROR"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAVAILABLE = "UNAVAILABLE"
    MALFORMED_RESPONSE = "MALFORMED_RESPONSE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


def classify_error(exc: Exception) -> tuple[ErrorClassification, bool, float | None]:
    """
    Classifies exceptions into typed ErrorClassification, transient flag, and Retry-After delay (Step 4).
    Transient failures (TIMEOUT, RATE_LIMITED, UNAVAILABLE) are eligible for retry.
    Non-transient failures (AUTH_ERROR, FORBIDDEN, INVALID_REQUEST) fast-fail without retrying.
    """
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ProviderTimeoutError)):
        return ErrorClassification.TIMEOUT, True, None
    if isinstance(exc, ProviderRateLimitError):
        return ErrorClassification.RATE_LIMITED, True, exc.retry_after
    if isinstance(exc, ProviderCredentialError):
        return ErrorClassification.AUTH_ERROR, False, None
    if isinstance(exc, ProviderCapabilityUnsupportedError):
        return ErrorClassification.INVALID_REQUEST, False, None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        status_code = exc.response.status_code
        retry_sec = parse_retry_after(exc)
        if status_code == 429:
            return ErrorClassification.RATE_LIMITED, True, retry_sec or 5.0
        elif status_code == 401:
            return ErrorClassification.AUTH_ERROR, False, None
        elif status_code == 403:
            return ErrorClassification.FORBIDDEN, False, None
        elif status_code == 404:
            return ErrorClassification.NOT_FOUND, False, None
        elif 400 <= status_code < 500:
            return ErrorClassification.INVALID_REQUEST, False, None
        elif status_code in (502, 503, 504):
            return ErrorClassification.UNAVAILABLE, True, retry_sec or 2.0
        else:
            return ErrorClassification.INTERNAL_ERROR, True, None
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return ErrorClassification.MALFORMED_RESPONSE, False, None
    if isinstance(exc, (ConnectionError, OSError, httpx.HTTPError)):
        return ErrorClassification.UNAVAILABLE, True, None
    return ErrorClassification.INTERNAL_ERROR, False, None


def _safe_provider_error(exc: BaseException) -> str:
    """Return bounded diagnostics without credential-like values or request data."""
    message = str(exc)[:240]
    message = re.sub(
        r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)"
        r"(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2[REDACTED]",
        message,
    )
    message = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", message)
    return message


class ProviderDeadlineConfig(BaseModel):
    """Centralized deadline config per provider call (Step 4)."""

    connect_timeout_seconds: float = 3.0
    read_timeout_seconds: float = 10.0
    overall_timeout_seconds: float = 15.0
    agent_deadline_seconds: float = 30.0


class ProviderAttemptRecord(BaseModel):
    """Record of an individual provider attempt in execution sequence (Step 4)."""

    provider_id: str
    domain: str
    operation: str
    attempt_number: int
    started_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    latency_ms: float = 0.0
    success: bool = False
    error_classification: ErrorClassification | None = None
    error_message: str | None = None


class ProviderExecutionReport(BaseModel):
    """Bounded metadata report summarizing multi-tier execution (Step 4)."""

    domain: str
    operation: str
    tenant_id: str
    success: bool
    selected_provider_id: str | None = None
    total_latency_ms: float = 0.0
    attempts: list[ProviderAttemptRecord] = Field(default_factory=list)
    diagnostics: SelectionDiagnostics


class ProviderExecutionEngine:
    """
    Centralized Provider Execution Engine (Step 4 & Step 3 Boundary Enforcements).
    Orchestrates deadline budgeting, circuit breakers, error classification, retry backoff,
    and deterministic failover across provider adapters while enforcing per-agent capability ceilings.
    """

    def __init__(
        self,
        selection_engine: SelectionEngine | None = None,
        cache_errors_as_misses: bool = True,
    ) -> None:
        self.selection_engine = selection_engine or global_selection_engine
        self.cache_errors_as_misses = cache_errors_as_misses
        self._breakers: dict[str, CircuitBreaker] = {}

    def get_circuit_breaker(self, provider_id: str) -> CircuitBreaker:
        """Gets or creates circuit breaker for provider_id (Step 4)."""
        if provider_id not in self._breakers:
            self._breakers[provider_id] = CircuitBreaker(
                name=f"CB_{provider_id}",
                fail_max=4,
                reset_timeout=30.0,
            )
        return self._breakers[provider_id]

    async def execute_with_failover(
        self,
        registry: Any,
        domain: str,
        operation: str,
        request: Any = None,
        context: ProviderContext | None = None,
        region: str = "global",
        fallback_func: Callable[..., Coroutine[Any, Any, ProviderResult]] | None = None,
        deadline_config: ProviderDeadlineConfig | None = None,
        max_retries_per_provider: int = 2,
        **kwargs: Any,
    ) -> ProviderResult:
        """
        Executes domain request with deterministic provider selection, deadline budgeting,
        per-agent boundary ceiling enforcement, circuit breaker protection, transient retry,
        and multi-tier failover (Step 4 & Step 3).
        """
        ctx = context or ProviderContext(tenant_id=kwargs.get("tenant_id", "default"))
        cfg = deadline_config or ProviderDeadlineConfig()

        # Enforce per-agent capability ceilings from AgentRegistry
        agent_id = kwargs.get("agent_id") or f"travelbrain.{domain}"
        from services.common.agents.registry import DEFAULT_AGENT_REGISTRY

        try:
            agent_cap = DEFAULT_AGENT_REGISTRY.get(agent_id)
            agent_deadline_cap = float(agent_cap.timeout_seconds)
            agent_max_attempts_cap = agent_cap.max_attempts
        except KeyError:
            agent_deadline_cap = cfg.agent_deadline_seconds
            agent_max_attempts_cap = None

        agent_deadline = (
            min(ctx.deadline_seconds, agent_deadline_cap)
            if ctx.deadline_seconds > 0
            else min(cfg.agent_deadline_seconds, agent_deadline_cap)
        )
        max_retries = kwargs.get("max_retries", max_retries_per_provider)
        if agent_max_attempts_cap is not None:
            max_retries = min(max_retries, max(0, agent_max_attempts_cap - 1))

        start_time = time.perf_counter()
        attempted_providers: set[str] = set()
        attempts_history: list[ProviderAttemptRecord] = []

        while True:
            elapsed = time.perf_counter() - start_time
            remaining_deadline = agent_deadline - elapsed
            if remaining_deadline <= 0.05:
                logger.warning(
                    "Agent deadline (%.2fs) exceeded during failover execution for domain '%s'",
                    agent_deadline,
                    domain,
                )
                break

            (
                eligible,
                diagnostics,
            ) = await self.selection_engine.resolve_eligible_adapters(
                registry=registry,
                domain=domain,
                operation=operation,
                context=ctx,
                region=region,
                attempted_providers=attempted_providers,
            )

            if not eligible:
                logger.info(
                    "No remaining eligible adapters for domain '%s' (attempted: %s)",
                    domain,
                    attempted_providers,
                )
                break

            target_adapter = eligible[0]
            pid = target_adapter.provider_id
            attempted_providers.add(pid)
            breaker = self.get_circuit_breaker(pid)

            retry_count = 0
            adapter_timeout = min(cfg.overall_timeout_seconds, remaining_deadline)

            while retry_count <= max_retries:
                attempt_num = len(attempts_history) + 1
                call_start = time.perf_counter()
                attempt_rec = ProviderAttemptRecord(
                    provider_id=pid,
                    domain=domain,
                    operation=operation,
                    attempt_number=attempt_num,
                )

                try:
                    curr_elapsed = time.perf_counter() - start_time
                    curr_remaining = agent_deadline - curr_elapsed
                    if curr_remaining <= 0.05:
                        raise ProviderTimeoutError(
                            message=f"Deadline exceeded before call attempt {attempt_num}",
                            provider_id=pid,
                            domain=domain,
                            timeout_seconds=curr_remaining,
                        )

                    call_deadline = min(adapter_timeout, curr_remaining)

                    async def _raw_call(
                        target_adapter: Any = target_adapter,
                        call_deadline: Any = call_deadline,
                    ) -> ProviderResult:
                        async with asyncio.timeout(call_deadline):
                            result = await target_adapter.execute(
                                operation=operation,
                                request=request,
                                context=ctx,
                                **kwargs,
                            )
                            return ProviderResult.model_validate(result)

                    with tracer.start_as_current_span("ai.agent.provider.invoke") as provider_span:
                        provider_span.set_attribute("ai.tenant_id", ctx.tenant_id)
                        provider_span.set_attribute("ai.agent.domain", domain)
                        provider_span.set_attribute("ai.provider.id", pid)
                        provider_span.set_attribute("ai.provider.operation", operation)
                        provider_span.set_attribute("ai.provider.attempt", attempt_num)
                        res: ProviderResult = await breaker.call(_raw_call)

                    call_latency = (time.perf_counter() - call_start) * 1000.0
                    attempt_rec.latency_ms = round(call_latency, 2)
                    attempt_rec.success = True
                    attempts_history.append(attempt_rec)

                    total_latency = (time.perf_counter() - start_time) * 1000.0
                    report = ProviderExecutionReport(
                        domain=domain,
                        operation=operation,
                        tenant_id=ctx.tenant_id,
                        success=True,
                        selected_provider_id=pid,
                        total_latency_ms=round(total_latency, 2),
                        attempts=attempts_history,
                        diagnostics=diagnostics,
                    )

                    res.latency_ms = round(call_latency, 2)
                    res.adapter_version = target_adapter.adapter_version
                    res.retry_count = max(0, len(attempts_history) - 1)
                    res.provider_attempts = [
                        record.model_dump(mode="json") for record in attempts_history[-8:]
                    ]
                    if res.structured_data is None:
                        res.structured_data = {}
                    res.structured_data["execution_report"] = report.model_dump()
                    return res

                except asyncio.CancelledError:
                    logger.info("Provider execution cancelled for '%s'", pid)
                    raise
                except Exception as exc:  # noqa: BLE001
                    call_latency = (time.perf_counter() - call_start) * 1000.0
                    classification, is_transient, retry_after = classify_error(exc)
                    attempt_rec.latency_ms = round(call_latency, 2)
                    attempt_rec.success = False
                    attempt_rec.error_classification = classification
                    attempt_rec.error_message = _safe_provider_error(exc)
                    attempts_history.append(attempt_rec)

                    logger.warning(
                        "Provider '%s' attempt %d failed (%s, transient=%s): %s",
                        pid,
                        retry_count + 1,
                        classification.value,
                        is_transient,
                        _safe_provider_error(exc),
                    )

                    if is_transient and retry_count < max_retries:
                        retry_count += 1
                        delay = (
                            retry_after if retry_after else min(1.0 * (2 ** (retry_count - 1)), 5.0)
                        )
                        curr_rem = agent_deadline - (time.perf_counter() - start_time)
                        if curr_rem > delay:
                            await asyncio.sleep(delay)
                            continue
                    break

        total_latency = (time.perf_counter() - start_time) * 1000.0
        final_diagnostics = (
            diagnostics
            if "diagnostics" in locals()
            else SelectionDiagnostics(domain=domain, operation=operation, tenant_id=ctx.tenant_id)
        )
        report = ProviderExecutionReport(
            domain=domain,
            operation=operation,
            tenant_id=ctx.tenant_id,
            success=False,
            selected_provider_id=None,
            total_latency_ms=round(total_latency, 2),
            attempts=attempts_history,
            diagnostics=final_diagnostics,
        )

        if fallback_func:
            remaining_deadline = agent_deadline - (time.perf_counter() - start_time)
            if remaining_deadline > 0.05:
                logger.info("Executing fallback function for domain '%s'", domain)
                fallback_kwargs = dict(kwargs)
                for reserved_key in ("query", "destination", "dates", "tenant_id"):
                    fallback_kwargs.pop(reserved_key, None)
                try:
                    async with asyncio.timeout(remaining_deadline):
                        fb_res: ProviderResult = await fallback_func(
                            query=kwargs.get("query", ""),
                            destination=kwargs.get("destination"),
                            dates=kwargs.get("dates"),
                            tenant_id=ctx.tenant_id,
                            **fallback_kwargs,
                        )
                    fb_res.degraded = True
                    fb_res.is_estimate = True
                    fb_res.status = "FALLBACK"
                    fb_res.retry_count = len(attempts_history)
                    fb_res.provider_attempts = [
                        record.model_dump(mode="json") for record in attempts_history[-8:]
                    ]
                    if fb_res.structured_data is None:
                        fb_res.structured_data = {}
                    fb_res.structured_data["execution_report"] = report.model_dump()
                    return fb_res
                except asyncio.CancelledError:
                    raise
                except Exception as fb_exc:  # noqa: BLE001
                    logger.error(
                        "Fallback function failed for domain '%s' (%s)",
                        domain,
                        type(fb_exc).__name__,
                    )

        raise ProviderExecutionError(
            message=f"All provider adapters and fallbacks exhausted for domain '{domain}'",
            domain=domain,
            details={"execution_report": report.model_dump()},
        )

    execute_failover_chain = execute_with_failover


ExecutionEngine = ProviderExecutionEngine
global_execution_engine = ProviderExecutionEngine()
