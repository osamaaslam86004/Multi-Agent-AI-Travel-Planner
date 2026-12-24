"""Shadow / Canary Model Routing Policy Comparison Subsystem."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from services.common.llm.routing import ModelDescriptor, ModelRegistry, TaskProfile


@dataclass(frozen=True)
class ShadowRoutingConfig:
    """Canary targeting and candidate policy parameters for model routing comparison."""

    canary_tenant_allowlist: tuple[str, ...] = ()
    candidate_preferred_order: tuple[str, ...] = ("gemini", "groq", "local_huggingface")
    enabled: bool = True


@dataclass(frozen=True)
class ShadowRoutingComparison:
    """Recorded audit payload summarizing primary vs shadow candidate routing decision."""

    comparison_id: str
    tenant_id: str
    task_type: str
    primary_provider: str
    primary_model: str
    shadow_provider: str
    shadow_model: str
    matched: bool
    provider_mismatch: bool
    model_mismatch: bool
    cost_delta_usd: float
    quality_rank_delta: int
    reason_code: str
    primary_candidates: tuple[str, ...]
    shadow_candidates: tuple[str, ...]
    correlation_id: str | None = None
    attempt_id: str | None = None
    evaluated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "comparison_id": self.comparison_id,
            "tenant_id": self.tenant_id,
            "task_type": self.task_type,
            "primary_provider": self.primary_provider,
            "primary_model": self.primary_model,
            "shadow_provider": self.shadow_provider,
            "shadow_model": self.shadow_model,
            "matched": self.matched,
            "provider_mismatch": self.provider_mismatch,
            "model_mismatch": self.model_mismatch,
            "cost_delta_usd": self.cost_delta_usd,
            "quality_rank_delta": self.quality_rank_delta,
            "reason_code": self.reason_code,
            "primary_candidates": list(self.primary_candidates),
            "shadow_candidates": list(self.shadow_candidates),
            "correlation_id": self.correlation_id,
            "attempt_id": self.attempt_id,
            "evaluated_at": self.evaluated_at,
        }


class ShadowRoutingEngine:
    """Executes non-blocking shadow routing policy comparisons alongside production model selection."""

    def __init__(
        self,
        primary_registry: ModelRegistry,
        candidate_registry: ModelRegistry | None = None,
        config: ShadowRoutingConfig | None = None,
    ) -> None:
        self.primary_registry = primary_registry
        self.candidate_registry = candidate_registry or primary_registry
        self.config = config or ShadowRoutingConfig()

    def is_eligible(self, tenant_id: str) -> bool:
        if not self.config.enabled:
            return False
        if (
            self.config.canary_tenant_allowlist
            and tenant_id not in self.config.canary_tenant_allowlist
        ):
            return False
        return True

    def evaluate(
        self,
        profile: TaskProfile,
        primary_selection: list[ModelDescriptor],
        preferred_primary: list[str] | None = None,
        preferred_candidate: list[str] | None = None,
        tenant_id: str = "default",
        correlation_id: str | None = None,
        attempt_id: str | None = None,
    ) -> ShadowRoutingComparison | None:
        """Compares primary routing selection against candidate canary routing without mutating production routing."""
        if not self.is_eligible(tenant_id):
            return None

        candidate_preferred = (
            preferred_candidate
            if preferred_candidate is not None
            else list(self.config.candidate_preferred_order)
        )
        shadow_selection = self.candidate_registry.route(profile, preferred=candidate_preferred)

        if not primary_selection and not shadow_selection:
            primary_top_p = "NONE"
            primary_top_m = "NONE"
            shadow_top_p = "NONE"
            shadow_top_m = "NONE"
            matched = True
            provider_mismatch = False
            model_mismatch = False
            cost_delta = 0.0
            quality_delta = 0
            reason = "BOTH_EMPTY"
        elif not primary_selection or not shadow_selection:
            primary_top_p = primary_selection[0].provider if primary_selection else "NONE"
            primary_top_m = primary_selection[0].model_id if primary_selection else "NONE"
            shadow_top_p = shadow_selection[0].provider if shadow_selection else "NONE"
            shadow_top_m = shadow_selection[0].model_id if shadow_selection else "NONE"
            matched = False
            provider_mismatch = True
            model_mismatch = True
            cost_delta = 0.0
            quality_delta = 0
            reason = "CANDIDATE_AVAILABILITY_MISMATCH"
        else:
            p_top = primary_selection[0]
            s_top = shadow_selection[0]
            primary_top_p = p_top.provider
            primary_top_m = p_top.model_id
            shadow_top_p = s_top.provider
            shadow_top_m = s_top.model_id

            provider_mismatch = p_top.provider != s_top.provider
            model_mismatch = (p_top.provider, p_top.model_id) != (s_top.provider, s_top.model_id)
            matched = not model_mismatch

            p_cost = p_top.input_cost_per_million + p_top.output_cost_per_million
            s_cost = s_top.input_cost_per_million + s_top.output_cost_per_million
            cost_delta = round(s_cost - p_cost, 6)

            quality_delta = s_top.quality_rank - p_top.quality_rank

            if matched:
                reason = "MATCH"
            elif provider_mismatch:
                reason = "PROVIDER_MISMATCH"
            elif quality_delta != 0:
                reason = "QUALITY_RANK_DIFF"
            else:
                reason = "MODEL_VERSION_DIFF"

        comparison_id = f"srcmp_{uuid.uuid4().hex[:14]}"
        return ShadowRoutingComparison(
            comparison_id=comparison_id,
            tenant_id=tenant_id,
            task_type=profile.task,
            primary_provider=primary_top_p,
            primary_model=primary_top_m,
            shadow_provider=shadow_top_p,
            shadow_model=shadow_top_m,
            matched=matched,
            provider_mismatch=provider_mismatch,
            model_mismatch=model_mismatch,
            cost_delta_usd=cost_delta,
            quality_rank_delta=quality_delta,
            reason_code=reason,
            primary_candidates=tuple(m.provider for m in primary_selection),
            shadow_candidates=tuple(m.provider for m in shadow_selection),
            correlation_id=correlation_id,
            attempt_id=attempt_id,
        )
