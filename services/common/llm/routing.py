"""LLM-specific model capability registry and deterministic task router."""

from dataclasses import dataclass
from typing import ClassVar, Literal

from services.core.config.llm import LLMSettings


@dataclass(frozen=True)
class LLMRequestOptions:
    temperature: float = 0.2
    max_output_tokens: int = 2048
    top_p: float | None = None
    structured: bool = False
    supported_by_provider: ClassVar[dict[str, frozenset[str]]] = {
        "groq": frozenset({"temperature", "max_output_tokens", "top_p", "structured"}),
        "gemini": frozenset({"temperature", "max_output_tokens", "top_p", "structured"}),
        "local_huggingface": frozenset({"temperature", "max_output_tokens", "top_p", "structured"}),
    }

    def validate_for(self, provider: str) -> None:
        if provider not in self.supported_by_provider:
            raise ValueError(f"No request-option capability declaration for provider: {provider}")
        if not 0 <= self.temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if self.top_p is not None and not 0 < self.top_p <= 1:
            raise ValueError("top_p must be in (0, 1]")
        if self.max_output_tokens < 1:
            raise ValueError("max_output_tokens must be positive")
        if self.structured and "structured" not in self.supported_by_provider[provider]:
            raise ValueError(f"Provider {provider} does not support structured output")
        for option, value in (
            ("top_p", self.top_p),
            ("temperature", self.temperature),
            ("max_output_tokens", self.max_output_tokens),
        ):
            if value is not None and option not in self.supported_by_provider[provider]:
                raise ValueError(f"Provider {provider} does not support option {option}")


@dataclass(frozen=True)
class ModelDescriptor:
    provider: str
    model_id: str
    tasks: frozenset[str]
    structured: bool
    context_tokens: int
    max_output_tokens: int
    local: bool
    enabled: bool = True
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0
    latency_rank: int = 100
    quality_rank: int = 100
    allowed_data_classifications: frozenset[str] = frozenset({"public", "internal"})
    supports_tools: bool = False


@dataclass(frozen=True)
class TaskProfile:
    task: str
    structured: bool = False
    max_input_tokens: int = 12000
    output_tokens: int = 2048
    data_classification: Literal["public", "internal", "sensitive"] = "internal"
    allow_local: bool = True
    requires_tools: bool = False


class ModelRegistry:
    def __init__(self, models: list[ModelDescriptor] | None = None) -> None:
        self._models = {m.provider: m for m in (models or [])}

    def register(self, model: ModelDescriptor) -> None:
        self._models[model.provider] = model

    def route(
        self, profile: TaskProfile, preferred: list[str] | None = None
    ) -> list[ModelDescriptor]:
        candidates = [
            m
            for m in self._models.values()
            if m.enabled
            and profile.task in m.tasks
            and (not profile.structured or m.structured)
            and m.context_tokens >= profile.max_input_tokens + profile.output_tokens
            and profile.output_tokens <= m.max_output_tokens
            and (profile.allow_local or not m.local)
            and profile.data_classification in m.allowed_data_classifications
            and (not profile.requires_tools or m.supports_tools)
        ]
        rank = {provider: i for i, provider in enumerate(preferred or [])}
        return sorted(
            candidates,
            key=lambda m: (
                rank.get(m.provider, len(rank)),
                m.quality_rank,
                m.input_cost_per_million + m.output_cost_per_million,
                m.latency_rank,
                m.provider,
                m.model_id,
            ),
        )


global_model_registry = ModelRegistry()


def configured_registry(settings: LLMSettings) -> ModelRegistry:
    """Build descriptors from typed LLM settings; ordering remains explicit policy."""
    registry = ModelRegistry()
    enabled = set(settings.enabled_models)
    registry.register(
        ModelDescriptor(
            "groq",
            settings.groq_model,
            frozenset(
                {
                    "classification",
                    "extraction",
                    "summarization",
                    "itinerary_synthesis",
                    "structured_repair",
                }
            ),
            True,
            32768,
            8192,
            False,
            enabled="groq" in enabled,
            input_cost_per_million=0.59,
            output_cost_per_million=0.79,
            latency_rank=1,
            quality_rank=2,
        )
    )
    registry.register(
        ModelDescriptor(
            "gemini",
            settings.gemini_model,
            frozenset(
                {
                    "classification",
                    "extraction",
                    "summarization",
                    "itinerary_synthesis",
                    "structured_repair",
                    "evidence_review",
                }
            ),
            True,
            1048576,
            8192,
            False,
            enabled="gemini" in enabled,
            input_cost_per_million=0.15,
            output_cost_per_million=0.60,
            latency_rank=2,
            quality_rank=1,
        )
    )
    registry.register(
        ModelDescriptor(
            "local_huggingface",
            settings.local_llm_model,
            frozenset(
                {
                    "classification",
                    "extraction",
                    "normalization",
                    "summarization",
                    "itinerary_synthesis",
                    "structured_repair",
                    "evidence_review",
                }
            ),
            True,
            settings.local_llm_max_context_tokens,
            4096,
            True,
            latency_rank=3,
            quality_rank=3,
            allowed_data_classifications=frozenset({"public", "internal", "sensitive"}),
            enabled=settings.local_runtime_backend != "disabled" and "local_huggingface" in enabled,
        )
    )
    return registry
