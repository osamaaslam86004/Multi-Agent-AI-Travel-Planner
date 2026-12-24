"""Shadow / Canary Claim Validation Policy Comparison Subsystem."""

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from services.common.ai_trust.claims import Claim, ClaimValidator


@dataclass(frozen=True)
class ShadowClaimPolicy:
    """Canary targeting and candidate policy parameters for claim-level evidence validation."""

    canary_tenant_allowlist: tuple[str, ...] = ()
    candidate_freshness_seconds: dict[str, int] | None = None
    enabled: bool = True


@dataclass(frozen=True)
class ShadowClaimComparison:
    """Recorded audit payload summarizing primary vs shadow candidate claim validation result."""

    comparison_id: str
    tenant_id: str
    claim_id: str
    domain: str
    primary_status: str
    primary_confidence: float
    shadow_status: str
    shadow_confidence: float
    matched: bool
    status_mismatch: bool
    confidence_delta: float
    reason_code: str
    claim_text_hash: str
    evidence_count: int
    evaluated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "comparison_id": self.comparison_id,
            "tenant_id": self.tenant_id,
            "claim_id": self.claim_id,
            "domain": self.domain,
            "primary_status": self.primary_status,
            "primary_confidence": self.primary_confidence,
            "shadow_status": self.shadow_status,
            "shadow_confidence": self.shadow_confidence,
            "matched": self.matched,
            "status_mismatch": self.status_mismatch,
            "confidence_delta": self.confidence_delta,
            "reason_code": self.reason_code,
            "claim_text_hash": self.claim_text_hash,
            "evidence_count": self.evidence_count,
            "evaluated_at": self.evaluated_at,
        }


class ShadowClaimEngine:
    """Executes non-blocking shadow claim validation comparison alongside primary claim verification."""

    def __init__(
        self,
        policy: ShadowClaimPolicy | None = None,
    ) -> None:
        self.policy = policy or ShadowClaimPolicy()

    def is_eligible(self, tenant_id: str) -> bool:
        if not self.policy.enabled:
            return False
        if (
            self.policy.canary_tenant_allowlist
            and tenant_id not in self.policy.canary_tenant_allowlist
        ):
            return False
        return True

    def evaluate(
        self,
        claim: Claim,
        primary_result: Claim,
        primary_validator: ClaimValidator,
        candidate_validator: ClaimValidator,
        tenant_id: str = "default",
    ) -> ShadowClaimComparison | None:
        """Compares primary claim validation against candidate claim validation policy."""
        if not self.is_eligible(tenant_id):
            return None

        shadow_result = candidate_validator.validate(claim)

        p_status = str(primary_result.status.value)
        s_status = str(shadow_result.status.value)

        p_conf = float(primary_result.confidence or 0.0)
        s_conf = float(shadow_result.confidence or 0.0)

        status_mismatch = p_status != s_status
        confidence_delta = round(s_conf - p_conf, 4)
        matched = not status_mismatch and abs(confidence_delta) < 0.001

        if matched:
            reason = "MATCH"
        elif status_mismatch:
            if p_status == "VERIFIED_SOURCE_FACT" and s_status == "UNSUPPORTED":
                reason = "STRICT_CANARY_REJECTED"
            elif p_status == "UNSUPPORTED" and s_status == "VERIFIED_SOURCE_FACT":
                reason = "CANARY_RELAXED_ACCEPTED"
            else:
                reason = "STATUS_MISMATCH"
        else:
            reason = "CONFIDENCE_DRIFT"

        text_hash = hashlib.sha256(claim.text.encode("utf-8")).hexdigest()[:16]

        comparison_id = f"sclmp_{uuid.uuid4().hex[:14]}"
        return ShadowClaimComparison(
            comparison_id=comparison_id,
            tenant_id=tenant_id,
            claim_id=claim.claim_id,
            domain=claim.domain,
            primary_status=p_status,
            primary_confidence=p_conf,
            shadow_status=s_status,
            shadow_confidence=s_conf,
            matched=matched,
            status_mismatch=status_mismatch,
            confidence_delta=confidence_delta,
            reason_code=reason,
            claim_text_hash=text_hash,
            evidence_count=len(claim.evidence_refs),
        )
