"""
Provider Quality Evaluation, Component Scoring, and Explainability Engine (Step 7).
"""

import logging
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.providers.quality")


class QualityDimension(str, Enum):
    """Quality evaluation dimensions for provider scoring (Step 7)."""

    SCHEMA_VALIDITY = "schema_validity"
    COMPLETENESS = "completeness"
    SOURCE_AUTHORITY = "source_authority"
    FRESHNESS = "freshness"
    GEO_RELEVANCE = "geo_relevance"
    CONSISTENCY = "consistency"
    USER_FEEDBACK = "user_feedback"


class QualityComponentScore(BaseModel):
    """Explainable component score with dimension, score (0.0-1.0), weight, reason code, and notes (Step 7)."""

    dimension: QualityDimension
    score: float = Field(
        ge=0.0, le=1.0, description="Component score between 0.0 and 1.0"
    )
    weight: float = Field(
        ge=0.0, le=1.0, default=1.0, description="Weight factor for overall calculation"
    )
    reason_code: str = Field(
        description="Structured reason code explaining score derivation"
    )
    notes: str | None = Field(default=None, description="Safe diagnostic summary")


class QualityEvaluationResult(BaseModel):
    """Explainable provider quality evaluation result (Step 7).
    Separates quality scoring from availability and circuit breaker health.
    """

    provider_id: str
    domain: str
    overall_score: float = Field(
        ge=0.0, le=1.0, description="Weighted average quality score"
    )
    component_scores: dict[str, QualityComponentScore] = Field(default_factory=dict)
    evaluated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def get_summary(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "domain": self.domain,
            "overall_score": round(self.overall_score, 4),
            "dimensions_evaluated": list(self.component_scores.keys()),
            "evaluated_at": self.evaluated_at,
        }


class ProviderQualityEvaluator:
    """Evaluates provider output quality deterministically across multiple dimensions (Step 7)."""

    @staticmethod
    def evaluate(
        res: ProviderResult,
        domain: str,
        request_params: dict[str, Any] | None = None,
        user_feedback_score: float | None = None,
    ) -> QualityEvaluationResult:
        """Evaluates explainable quality score for a ProviderResult (Step 7)."""
        pid = res.provider_id or "unknown"
        components: dict[str, QualityComponentScore] = {}

        # 1. Schema Validity & Format Completeness
        if res.degraded:
            components[QualityDimension.SCHEMA_VALIDITY.value] = QualityComponentScore(
                dimension=QualityDimension.SCHEMA_VALIDITY,
                score=0.4,
                weight=1.0,
                reason_code="DEGRADED_FALLBACK_PAYLOAD",
                notes="Result generated via degraded fallback mode",
            )
        elif res.structured_data is not None:
            components[QualityDimension.SCHEMA_VALIDITY.value] = QualityComponentScore(
                dimension=QualityDimension.SCHEMA_VALIDITY,
                score=1.0,
                weight=1.0,
                reason_code="VALID_STRUCTURED_SCHEMA",
                notes="Payload contains valid typed structured_data",
            )
        elif res.text and len(res.text.strip()) > 20:
            components[QualityDimension.SCHEMA_VALIDITY.value] = QualityComponentScore(
                dimension=QualityDimension.SCHEMA_VALIDITY,
                score=0.8,
                weight=1.0,
                reason_code="VALID_UNSTRUCTURED_TEXT",
                notes="Payload contains non-empty unstructured text",
            )
        else:
            components[QualityDimension.SCHEMA_VALIDITY.value] = QualityComponentScore(
                dimension=QualityDimension.SCHEMA_VALIDITY,
                score=0.2,
                weight=1.0,
                reason_code="EMPTY_OR_TRUNCATED_TEXT",
                notes="Payload contains sparse or empty text",
            )

        # 2. Source Authority
        source_str = (res.source or "").lower()
        pname_str = (res.provider_name or "").lower()
        if "official" in pname_str or "embassy" in pname_str or "state" in source_str:
            auth_score = 1.0
            auth_reason = "OFFICIAL_GOVT_AUTHORITY"
        elif (
            "mcp" in source_str
            or "mcp" in pname_str
            or "tavily" in source_str
            or "openweather" in source_str
        ):
            auth_score = 0.9
            auth_reason = "VERIFIED_PRIMARY_API"
        elif res.is_estimate or "fallback" in source_str:
            auth_score = 0.5
            auth_reason = "HISTORICAL_ESTIMATE_FALLBACK"
        else:
            auth_score = 0.7
            auth_reason = "STANDARD_AGGREGATOR"

        components[QualityDimension.SOURCE_AUTHORITY.value] = QualityComponentScore(
            dimension=QualityDimension.SOURCE_AUTHORITY,
            score=auth_score,
            weight=1.0,
            reason_code=auth_reason,
            notes=f"Evaluated source authority for source '{res.source}'",
        )

        # 3. Freshness Decay
        if res.is_stale:
            fresh_score = 0.3
            fresh_reason = "STALE_CACHE_EXPIRED"
        elif res.fetched_at:
            try:
                fetched_dt = datetime.fromisoformat(res.fetched_at)
                age_hours = (datetime.now(UTC) - fetched_dt).total_seconds() / 3600.0
                if age_hours <= 1.0:
                    fresh_score = 1.0
                    fresh_reason = "FRESH_LIVE_DATA"
                elif age_hours <= 12.0:
                    fresh_score = 0.85
                    fresh_reason = "RECENT_CACHED_DATA"
                else:
                    fresh_score = 0.65
                    fresh_reason = "OLDER_CACHED_DATA"
            except Exception:  # noqa: BLE001
                fresh_score = 0.7
                fresh_reason = "FRESHNESS_TIMESTAMP_UNPARSABLE"
        else:
            fresh_score = 0.7
            fresh_reason = "NO_FETCH_TIMESTAMP"

        components[QualityDimension.FRESHNESS.value] = QualityComponentScore(
            dimension=QualityDimension.FRESHNESS,
            score=fresh_score,
            weight=1.0,
            reason_code=fresh_reason,
            notes=f"Freshness evaluated (is_stale={res.is_stale})",
        )

        # 4. Consistency & Completeness
        if res.quality_score > 0.0 and res.quality_score != 1.0:
            comp_score = min(1.0, max(0.0, res.quality_score))
            comp_reason = "PROVIDER_REPORTED_QUALITY"
        else:
            comp_score = 0.9 if not res.degraded else 0.5
            comp_reason = "DEFAULT_COMPLETENESS_ESTIMATE"

        components[QualityDimension.COMPLETENESS.value] = QualityComponentScore(
            dimension=QualityDimension.COMPLETENESS,
            score=comp_score,
            weight=0.8,
            reason_code=comp_reason,
            notes="Completeness derived from provider result metadata",
        )

        # 5. Optional User Feedback
        if user_feedback_score is not None:
            clamped_fb = min(1.0, max(0.0, user_feedback_score))
            components[QualityDimension.USER_FEEDBACK.value] = QualityComponentScore(
                dimension=QualityDimension.USER_FEEDBACK,
                score=clamped_fb,
                weight=1.2,
                reason_code="USER_EXPLICIT_FEEDBACK",
                notes=f"User feedback score provided: {clamped_fb}",
            )

        # Calculate weighted average
        total_weighted_score = sum(c.score * c.weight for c in components.values())
        total_weight = sum(c.weight for c in components.values())
        overall = total_weighted_score / total_weight if total_weight > 0 else 0.5

        return QualityEvaluationResult(
            provider_id=pid,
            domain=domain,
            overall_score=round(overall, 4),
            component_scores=components,
        )


global_quality_evaluator = ProviderQualityEvaluator()
