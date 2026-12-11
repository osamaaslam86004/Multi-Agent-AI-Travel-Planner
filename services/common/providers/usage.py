"""
Provider Usage Tracking, Idempotent Persistence, and Bounded Metrics Aggregator (Step 7).
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from services.common.providers.cost import ProviderCostEstimate, global_cost_catalog
from services.common.providers.quality import QualityEvaluationResult

logger = logging.getLogger("travelbrain.providers.usage")


class ProviderUsageRecord(BaseModel):
    """Usage accounting model linking provider execution to workflow context (Step 7).
    Links tenant, trip, correlation, attempt, event, provider, and operation idempotently.
    """

    usage_id: str = Field(default_factory=lambda: f"usg_{uuid.uuid4().hex[:12]}")
    tenant_id: str = "default"
    trip_id: str | None = None
    correlation_id: str | None = None
    attempt_id: str | None = None
    event_id: str | None = None
    provider_id: str
    domain: str
    operation: str
    cost_metadata: ProviderCostEstimate
    quality_evaluation: QualityEvaluationResult | None = None
    idempotency_key: str
    recorded_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "usage_id": self.usage_id,
            "tenant_id": self.tenant_id,
            "trip_id": self.trip_id,
            "correlation_id": self.correlation_id,
            "attempt_id": self.attempt_id,
            "event_id": self.event_id,
            "provider_id": self.provider_id,
            "domain": self.domain,
            "operation": self.operation,
            "pricing_model": self.cost_metadata.pricing_model.value,
            "estimated_cost": str(self.cost_metadata.estimated_cost)
            if self.cost_metadata.estimated_cost is not None
            else None,
            "actual_cost": str(self.cost_metadata.actual_cost)
            if self.cost_metadata.actual_cost is not None
            else None,
            "currency": self.cost_metadata.currency,
            "quality_score": self.quality_evaluation.overall_score
            if self.quality_evaluation
            else None,
            "idempotency_key": self.idempotency_key,
            "recorded_at": self.recorded_at,
        }


class ProviderUsageTracker:
    """Tracks and aggregates provider execution usage idempotently over bounded windows (Step 7).
    Prevents unbounded metric label cardinality (no raw user ID, trip ID, or raw destination tags).
    """

    def __init__(self) -> None:
        self._seen_idempotency_keys: set[str] = set()
        self._usage_records: list[ProviderUsageRecord] = []
        # Aggregates by bounded key: (domain, provider_id, operation)
        self._bounded_aggregates: dict[str, dict[str, Any]] = {}

    def record_usage(
        self,
        tenant_id: str,
        provider_id: str,
        domain: str,
        operation: str,
        idempotency_key: str,
        trip_id: str | None = None,
        correlation_id: str | None = None,
        attempt_id: str | None = None,
        event_id: str | None = None,
        cost_estimate: ProviderCostEstimate | None = None,
        quality_eval: QualityEvaluationResult | None = None,
    ) -> ProviderUsageRecord | None:
        """Records provider usage idempotently (Step 7). Returns recorded record or None if duplicate."""
        if idempotency_key in self._seen_idempotency_keys:
            logger.debug(
                "Duplicate provider usage write suppressed for key '%s'",
                idempotency_key,
            )
            return None

        cost = cost_estimate or global_cost_catalog.calculate_cost(
            domain=domain, provider_id=provider_id, operation=operation
        )

        record = ProviderUsageRecord(
            tenant_id=tenant_id,
            trip_id=trip_id,
            correlation_id=correlation_id,
            attempt_id=attempt_id,
            event_id=event_id,
            provider_id=provider_id,
            domain=domain,
            operation=operation,
            cost_metadata=cost,
            quality_evaluation=quality_eval,
            idempotency_key=idempotency_key,
        )

        self._seen_idempotency_keys.add(idempotency_key)
        self._usage_records.append(record)

        # Update bounded aggregate metrics (safe, low-cardinality labels only)
        agg_key = f"{domain}:{provider_id}:{operation}"
        if agg_key not in self._bounded_aggregates:
            self._bounded_aggregates[agg_key] = {
                "domain": domain,
                "provider_id": provider_id,
                "operation": operation,
                "total_calls": 0,
                "total_actual_cost": 0.0,
                "quality_score_sum": 0.0,
                "quality_score_count": 0,
            }

        agg = self._bounded_aggregates[agg_key]
        agg["total_calls"] += 1
        if cost.actual_cost is not None:
            agg["total_actual_cost"] += float(cost.actual_cost)
        if quality_eval is not None:
            agg["quality_score_sum"] += quality_eval.overall_score
            agg["quality_score_count"] += 1

        return record

    def get_aggregated_metrics(self, domain: str | None = None) -> list[dict[str, Any]]:
        """Returns bounded aggregated performance and cost metrics (Step 7)."""
        res = []
        for key, agg in self._bounded_aggregates.items():
            if domain and agg["domain"] != domain:
                continue
            avg_q = (
                agg["quality_score_sum"] / agg["quality_score_count"]
                if agg["quality_score_count"] > 0
                else 1.0
            )
            res.append(
                {
                    "domain": agg["domain"],
                    "provider_id": agg["provider_id"],
                    "operation": agg["operation"],
                    "total_calls": agg["total_calls"],
                    "total_actual_cost_usd": round(agg["total_actual_cost"], 4),
                    "avg_quality_score": round(avg_q, 4),
                }
            )
        return res


global_usage_tracker = ProviderUsageTracker()
