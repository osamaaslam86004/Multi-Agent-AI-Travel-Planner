"""
Resilient Multi-Provider Fallback Chain Orchestrator with OpenTelemetry Instrumentation,
Shared Redis Circuit Breakers, and Priority-Ordered Failover (Groq -> Gemini -> Local Hugging Face).
"""

import contextvars
import logging
import time
from collections.abc import Sequence
from typing import Any

import httpx

try:
    from langchain_core.messages import BaseMessage
except ImportError:

    class BaseMessage:  # type: ignore[no-redef]
        def __init__(self, content: str):
            self.content = content


try:
    from opentelemetry.trace import StatusCode
except ImportError:

    class StatusCode:  # type: ignore[no-redef]
        OK = "OK"
        ERROR = "ERROR"


from services.common.llm.routing import LLMRequestOptions, TaskProfile, configured_registry
from services.common.llm_provider import (
    BaseLLMProvider,
    GeminiLLMProvider,
    GroqLLMProvider,
    LocalHuggingFaceProvider,
)
from services.common.resilience import (
    CircuitBreaker,
    CircuitBreakerOpenException,
)
from services.common.schemas import LLMResult
from services.common.telemetry import get_tracer, record_llm_metrics
from services.core.config import get_settings
from services.core.feature_flags import get_feature_flag_manager

logger = logging.getLogger("travelbrain.resilient_chain")
tracer = get_tracer("travelbrain.llm")


def calculate_cost_estimate(
    provider_name: str, model_name: str, prompt_tokens: int, completion_tokens: int
) -> float:
    """Calculate estimated cost in USD based on provider pricing."""
    p_lower = provider_name.lower()
    if "groq" in p_lower:
        return (prompt_tokens * 0.59 / 1_000_000.0) + (completion_tokens * 0.79 / 1_000_000.0)
    elif "gemini" in p_lower:
        return (prompt_tokens * 0.15 / 1_000_000.0) + (completion_tokens * 0.60 / 1_000_000.0)
    return 0.0


class ResilientLLMChain:
    """
        Orchestrates a 3-tier resilient fallback chain:
        1. Primary: GroqLLMProvider (High-speed cloud inference)
        2. Cloud Fallback: GeminiLLMProvider (Google Cloud AI)
    3. Local fallback: ExternalLocalRuntimeProvider (OpenAI-compatible HTTP runtime)
    """

    def __init__(
        self,
        providers: Sequence[BaseLLMProvider] | None = None,
        enable_circuit_breaker: bool = True,
        redis_client: Any = None,
    ):
        if providers:
            self.providers = list(providers)
        else:
            self.providers = [
                GroqLLMProvider(),
                GeminiLLMProvider(),
                LocalHuggingFaceProvider(),
            ]
        self.enable_circuit_breaker = enable_circuit_breaker
        self.redis_client = redis_client
        self._route_decisions_var: contextvars.ContextVar[list[dict[str, str]] | None] = (
            contextvars.ContextVar(f"llm_route_decisions_{id(self)}", default=None)
        )
        self.circuit_breakers: dict[str, CircuitBreaker] = {
            "groq": CircuitBreaker(
                "GroqLLMBreaker",
                fail_max=3,
                reset_timeout=45.0,
                redis_client=redis_client,
            ),
            "gemini": CircuitBreaker(
                "GeminiLLMBreaker",
                fail_max=3,
                reset_timeout=45.0,
                redis_client=redis_client,
            ),
            "local_huggingface": CircuitBreaker(
                "LocalLLMBreaker",
                fail_max=5,
                reset_timeout=15.0,
                redis_client=redis_client,
            ),
        }

    @property
    def last_route_decisions(self) -> list[dict[str, str]]:
        return self._route_decisions_var.get() or [] or []

    @last_route_decisions.setter
    def last_route_decisions(self, value: list[dict[str, str]]) -> None:
        self._route_decisions_var.set(value)

    async def generate(
        self,
        messages: list[BaseMessage],
        temperature: float = 0.3,
        tenant_id: str = "default",
        task_profile: TaskProfile | None = None,
        **kwargs: Any,
    ) -> LLMResult:
        options = LLMRequestOptions(
            temperature=temperature,
            max_output_tokens=int(kwargs.pop("max_tokens", 2048)),
            top_p=kwargs.get("top_p"),
            structured=False,
        )
        kwargs["max_tokens"] = options.max_output_tokens
        last_error: Exception | None = None
        attempt_history: list[dict[str, Any]] = []
        with tracer.start_as_current_span("llm.request") as root_span:
            self.last_route_decisions = []
            providers = await self._route_providers(
                task_profile, False, kwargs, messages, tenant_id
            )
            if not providers:
                raise RuntimeError("No eligible model supports requested task")
            for provider in providers:
                options.validate_for(provider.provider_name)
            for index, provider in enumerate(providers, start=1):
                provider_name = provider.provider_name
                model_name = provider.model_name
                if not provider.is_available():
                    logger.info(f"Skipping provider {provider_name} (unreachable or unconfigured).")
                    continue
                breaker = self.circuit_breakers.get(provider_name)
                start_time = time.perf_counter()
                with tracer.start_as_current_span(f"llm.provider.{provider_name}") as span:
                    span.set_attribute("llm.provider", provider_name)
                    span.set_attribute("llm.model", model_name)
                    span.set_attribute("llm.tier_priority", index)
                    try:
                        logger.info(
                            f"[Tier {index}] Attempting generation with {provider_name} ({model_name})..."
                        )
                        if self.enable_circuit_breaker and breaker:
                            result = await breaker.call(
                                provider.generate,
                                messages=messages,
                                temperature=temperature,
                                **kwargs,
                            )
                        else:
                            result = await provider.generate(
                                messages=messages,
                                temperature=temperature,
                                **kwargs,
                            )
                        prompt_tokens = result.token_usage.get("prompt_tokens", 0)
                        completion_tokens = result.token_usage.get("completion_tokens", 0)
                        total_tokens = result.token_usage.get("total_tokens", 0)
                        cost_est = calculate_cost_estimate(
                            provider_name, model_name, prompt_tokens, completion_tokens
                        )
                        span.set_attribute("llm.tokens.prompt", prompt_tokens)
                        span.set_attribute("llm.tokens.completion", completion_tokens)
                        span.set_attribute("llm.tokens.total", total_tokens)
                        span.set_attribute("llm.cost_usd", cost_est)
                        span.set_attribute("llm.latency_ms", result.latency_ms)
                        if span and hasattr(span, "set_status"):
                            span.set_status(StatusCode.OK)
                        root_span.set_attribute("llm.selected_provider", provider_name)
                        root_span.set_attribute("llm.selected_model", model_name)
                        root_span.set_attribute("llm.total_latency_ms", result.latency_ms)
                        root_span.set_attribute("llm.tokens.total", total_tokens)
                        if root_span and hasattr(root_span, "set_status"):
                            root_span.set_status(StatusCode.OK)
                        record_llm_metrics(
                            tenant_id=tenant_id,
                            provider=provider_name,
                            model=model_name,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            cost_estimate=cost_est,
                        )
                        logger.info(
                            f"Generation SUCCEEDED with {provider_name} "
                            f"(Latency: {result.latency_ms:.1f}ms, "
                            f"Tokens: {total_tokens}, Cost: ${cost_est:.6f})"
                        )
                        self.last_route_decisions.append(
                            {
                                "provider": provider_name,
                                "model": model_name,
                                "outcome": "selected",
                                "reason": "eligible_route",
                            }
                        )
                        return LLMResult.model_validate(result)
                    except (
                        httpx.HTTPError,
                        CircuitBreakerOpenException,
                        RuntimeError,
                        ValueError,
                        OSError,
                        TimeoutError,
                    ) as exc:
                        latency_ms = (time.perf_counter() - start_time) * 1000.0
                        last_error = exc
                        attempt_history.append(
                            {
                                "provider": provider_name,
                                "model": model_name,
                                "error": str(exc),
                                "latency_ms": latency_ms,
                            }
                        )
                        self.last_route_decisions.append(
                            {
                                "provider": provider_name,
                                "model": model_name,
                                "outcome": "failed",
                                "reason": type(exc).__name__,
                            }
                        )
                        if span and hasattr(span, "record_exception"):
                            span.record_exception(exc)
                        if span and hasattr(span, "set_status"):
                            span.set_status(StatusCode.ERROR, str(exc))
                        logger.warning(
                            f"[Tier {index} FAILED] {provider_name} ({model_name}) error: {exc}. "
                            f"Failing over to next available provider..."
                        )
            if root_span and hasattr(root_span, "set_status"):
                root_span.set_status(StatusCode.ERROR, "All LLM providers in fallback chain failed")
            summary = "; ".join(f"{a['provider']}: {a['error']}" for a in attempt_history)
            raise RuntimeError(
                f"ResilientLLMChain exhausted all providers without success. Attempt summary: [{summary}]"
            ) from last_error

    async def generate_structured(
        self,
        messages: list[BaseMessage],
        response_format: dict[str, Any],
        temperature: float = 0.1,
        tenant_id: str = "default",
        task_profile: TaskProfile | None = None,
        **kwargs: Any,
    ) -> LLMResult:
        options = LLMRequestOptions(
            temperature=temperature,
            max_output_tokens=int(kwargs.pop("max_tokens", 4096)),
            top_p=kwargs.get("top_p"),
            structured=True,
        )
        kwargs["max_tokens"] = options.max_output_tokens
        last_error: Exception | None = None
        attempt_history: list[dict[str, Any]] = []
        with tracer.start_as_current_span("llm.request.structured") as root_span:
            self.last_route_decisions = []
            providers = await self._route_providers(task_profile, True, kwargs, messages, tenant_id)
            if not providers:
                raise RuntimeError("No eligible model supports requested structured task")
            for provider in providers:
                options.validate_for(provider.provider_name)
            for index, provider in enumerate(providers, start=1):
                provider_name = provider.provider_name
                model_name = provider.model_name
                if not provider.is_available():
                    continue
                breaker = self.circuit_breakers.get(provider_name)
                time.perf_counter()
                with tracer.start_as_current_span(
                    f"llm.provider.{provider_name}.structured"
                ) as span:
                    span.set_attribute("llm.provider", provider_name)
                    span.set_attribute("llm.model", model_name)
                    span.set_attribute("llm.tier_priority", index)
                    try:
                        logger.info(
                            f"[Tier {index} Structured] Attempting generation with {provider_name}..."
                        )
                        if self.enable_circuit_breaker and breaker:
                            result = await breaker.call(
                                provider.generate_structured,
                                messages=messages,
                                response_format=response_format,
                                temperature=temperature,
                                **kwargs,
                            )
                        else:
                            result = await provider.generate_structured(
                                messages=messages,
                                response_format=response_format,
                                temperature=temperature,
                                **kwargs,
                            )
                        prompt_tokens = result.token_usage.get("prompt_tokens", 0)
                        completion_tokens = result.token_usage.get("completion_tokens", 0)
                        total_tokens = result.token_usage.get("total_tokens", 0)
                        cost_est = calculate_cost_estimate(
                            provider_name, model_name, prompt_tokens, completion_tokens
                        )
                        span.set_attribute("llm.tokens.total", total_tokens)
                        span.set_attribute("llm.latency_ms", result.latency_ms)
                        if span and hasattr(span, "set_status"):
                            span.set_status(StatusCode.OK)
                        root_span.set_attribute("llm.selected_provider", provider_name)
                        if root_span and hasattr(root_span, "set_status"):
                            root_span.set_status(StatusCode.OK)
                        record_llm_metrics(
                            tenant_id=tenant_id,
                            provider=provider_name,
                            model=model_name,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            cost_estimate=cost_est,
                        )
                        self.last_route_decisions.append(
                            {
                                "provider": provider_name,
                                "model": model_name,
                                "outcome": "selected",
                                "reason": "eligible_route",
                            }
                        )
                        return LLMResult.model_validate(result)
                    except (
                        httpx.HTTPError,
                        CircuitBreakerOpenException,
                        RuntimeError,
                        ValueError,
                        OSError,
                        TimeoutError,
                    ) as exc:
                        last_error = exc
                        attempt_history.append({"provider": provider_name, "error": str(exc)})
                        self.last_route_decisions.append(
                            {
                                "provider": provider_name,
                                "model": model_name,
                                "outcome": "failed",
                                "reason": type(exc).__name__,
                            }
                        )
                        if span and hasattr(span, "record_exception"):
                            span.record_exception(exc)
                        if span and hasattr(span, "set_status"):
                            span.set_status(StatusCode.ERROR, str(exc))
                        logger.warning(
                            f"[Tier {index} Structured FAILED] {provider_name} error: {exc}. Failing over..."
                        )
            if root_span and hasattr(root_span, "set_status"):
                root_span.set_status(StatusCode.ERROR, "All structured providers failed")
            summary = "; ".join(f"{a['provider']}: {a['error']}" for a in attempt_history)
            raise RuntimeError(
                f"ResilientLLMChain structured generation exhausted all providers: [{summary}]"
            ) from last_error

    async def _route_providers(
        self,
        profile: TaskProfile | None,
        structured: bool,
        kwargs: dict[str, Any],
        messages: list[BaseMessage],
        tenant_id: str,
    ) -> list[BaseLLMProvider]:
        settings = get_settings().llm
        task = profile or TaskProfile(
            "itinerary_synthesis" if structured else "summarization",
            structured=structured,
            max_input_tokens=max(
                1, sum(len(str(getattr(m, "content", ""))) for m in messages) // 4
            ),
            output_tokens=int(kwargs.get("max_tokens", 2048)),
        )
        task = TaskProfile(
            task=task.task,
            structured=structured,
            max_input_tokens=settings.task_max_input_tokens.get(task.task, task.max_input_tokens),
            output_tokens=settings.task_max_output_tokens.get(task.task, task.output_tokens),
            data_classification=task.data_classification,
            allow_local=settings.task_allow_local.get(task.task, task.allow_local),
            requires_tools=task.requires_tools,
        )
        flag_manager = get_feature_flag_manager()
        routing_enabled = settings.enable_task_model_routing and await flag_manager.is_enabled(
            "enable_task_model_routing",
            tenant_id=tenant_id,
            default=True,
        )
        if routing_enabled:
            preferred_names = settings.task_model_preferences.get(
                task.task, settings.fallback_chain
            )
        else:
            preferred_names = [settings.primary_provider, *settings.fallback_chain]
        preferred = ["local_huggingface" if name == "local" else name for name in preferred_names]
        descriptors = configured_registry(settings).route(task, preferred)
        enabled_descriptors = []
        for descriptor in descriptors:
            enabled = await flag_manager.is_enabled(
                f"enable_model_{descriptor.provider}",
                tenant_id=tenant_id,
                default=descriptor.enabled,
            )
            if descriptor.enabled and enabled:
                enabled_descriptors.append(descriptor)
        available = {provider.provider_name: provider for provider in self.providers}
        routed: list[BaseLLMProvider] = []
        for descriptor in enabled_descriptors:
            provider = available.get(descriptor.provider)
            if provider is None and descriptor.provider == "local_huggingface":
                provider = next((p for p in self.providers if "local" in p.provider_name), None)
            if provider is not None:
                provider.model_name = descriptor.model_id
                routed.append(provider)
        return routed
