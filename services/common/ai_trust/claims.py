"""Deterministic claim-level evidence and trust validation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class ClaimStatus(StrEnum):
    VERIFIED_SOURCE_FACT = "VERIFIED_SOURCE_FACT"
    ESTIMATE = "ESTIMATE"
    AI_INFERENCE = "AI_INFERENCE"
    CONFLICTED = "CONFLICTED"
    UNSUPPORTED = "UNSUPPORTED"


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    domain: str
    provider_status: str
    authority: str = "provider"
    fetched_at: datetime | None = None
    quality_score: float | None = None
    official_source: bool = False
    price_or_availability: bool = False


@dataclass(frozen=True)
class Claim:
    claim_id: str
    text: str
    domain: str
    evidence_refs: tuple[str, ...] = ()
    status: ClaimStatus = ClaimStatus.AI_INFERENCE
    confidence: float | None = None
    conflicts: tuple[str, ...] = ()


class ClaimValidator:
    def __init__(
        self, evidence: tuple[EvidenceRecord, ...], freshness_seconds: dict[str, int] | None = None
    ) -> None:
        self.evidence = {record.evidence_id: record for record in evidence}
        self.freshness_seconds = freshness_seconds or {
            "flight": 3600,
            "hotel": 3600,
            "requirements": 86400,
        }

    def validate(self, claim: Claim) -> Claim:
        if claim.conflicts:
            return Claim(**{**claim.__dict__, "status": ClaimStatus.CONFLICTED, "confidence": 0.0})
        if not claim.evidence_refs:
            return Claim(
                **{**claim.__dict__, "status": ClaimStatus.AI_INFERENCE, "confidence": 0.25}
            )
        records = [self.evidence.get(ref) for ref in claim.evidence_refs]
        if any(record is None for record in records):
            return Claim(**{**claim.__dict__, "status": ClaimStatus.UNSUPPORTED, "confidence": 0.0})
        evidence = [record for record in records if record is not None]
        if claim.domain in {"requirements", "visa", "safety"} and not all(
            r.official_source for r in evidence
        ):
            return Claim(**{**claim.__dict__, "status": ClaimStatus.UNSUPPORTED, "confidence": 0.0})
        now = datetime.now(UTC)
        threshold = self.freshness_seconds.get(claim.domain)
        for record in evidence:
            if (
                record.fetched_at
                and threshold is not None
                and (now - record.fetched_at).total_seconds() > threshold
            ):
                return Claim(
                    **{**claim.__dict__, "status": ClaimStatus.UNSUPPORTED, "confidence": 0.0}
                )
            if record.provider_status.upper() in {"UNAVAILABLE", "ERROR", "STALE"}:
                return Claim(
                    **{**claim.__dict__, "status": ClaimStatus.UNSUPPORTED, "confidence": 0.0}
                )
        estimated = any(
            r.provider_status.upper() in {"ESTIMATED", "CACHED", "FALLBACK"}
            or r.price_or_availability
            for r in evidence
        )
        confidence = min(
            [r.quality_score if r.quality_score is not None else 0.5 for r in evidence]
        )
        return Claim(
            **{
                **claim.__dict__,
                "status": ClaimStatus.ESTIMATE if estimated else ClaimStatus.VERIFIED_SOURCE_FACT,
                "confidence": max(0.0, min(1.0, confidence)),
            }
        )
