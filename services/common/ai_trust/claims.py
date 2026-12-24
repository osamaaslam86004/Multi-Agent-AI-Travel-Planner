from typing import ClassVar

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
    provider_id: str | None = None
    fetched_at: datetime | None = None
    expires_at: datetime | None = None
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
    """Validate claim support using provider evidence, not model-reported confidence."""

    DEFAULT_FRESHNESS_SECONDS: ClassVar[dict[str, int]] = {
        "flight": 3600,
        "hotel": 3600,
        "weather": 6 * 3600,
        "transport": 6 * 3600,
        "requirements": 24 * 3600,
        "visa": 24 * 3600,
        "safety": 24 * 3600,
        "activities": 24 * 3600,
        "destination": 7 * 24 * 3600,
    }
    AUTHORITY_SCORES: ClassVar[dict[str, float]] = {
        "government": 1.0,
        "official": 1.0,
        "official_government": 1.0,
        "primary": 0.95,
        "official_tourism": 0.95,
        "open_geo": 0.75,
        "open_data": 0.75,
        "commercial_api": 0.8,
        "verified_event": 0.85,
        "provider": 0.8,
        "aggregator": 0.65,
        "secondary": 0.6,
        "web_search": 0.45,
        "ugc": 0.35,
        "community_search": 0.35,
        "estimated": 0.5,
        "unknown": 0.4,
    }
    UNSUPPORTED_STATUSES: ClassVar[set[str]] = {
        "unavailable",
        "error",
        "failed",
        "stale",
        "degraded_fallback_expired",
        "unsupported",
    }
    ESTIMATE_STATUSES: ClassVar[set[str]] = {"estimated", "cached", "fallback", "degraded_fallback"}

    def __init__(
        self,
        evidence: tuple[EvidenceRecord, ...],
        freshness_seconds: dict[str, int] | None = None,
    ) -> None:
        self.evidence = {record.evidence_id: record for record in evidence}
        self.freshness_seconds = {
            **self.DEFAULT_FRESHNESS_SECONDS,
            **(freshness_seconds or {}),
        }

    @staticmethod
    def _domains_match(expected: str, actual: str) -> bool:
        aliases = {
            "visa": "requirements",
            "safety": "requirements",
            "entry_requirements": "requirements",
            "activity": "activities",
            "accommodation": "hotel",
            "transit": "transport",
        }
        return aliases.get(expected.casefold(), expected.casefold()) == aliases.get(
            actual.casefold(), actual.casefold()
        )

    @staticmethod
    def _result(claim: Claim, status: ClaimStatus, confidence: float) -> Claim:
        return Claim(
            claim_id=claim.claim_id,
            text=claim.text,
            domain=claim.domain,
            evidence_refs=claim.evidence_refs,
            status=status,
            confidence=max(0.0, min(1.0, confidence)),
            conflicts=claim.conflicts,
        )

    def validate(self, claim: Claim) -> Claim:
        if claim.conflicts:
            return self._result(claim, ClaimStatus.CONFLICTED, 0.0)
        if not claim.evidence_refs:
            return self._result(claim, ClaimStatus.AI_INFERENCE, 0.25)
        records = [self.evidence.get(ref) for ref in claim.evidence_refs]
        if any(record is None for record in records):
            return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
        evidence = [record for record in records if record is not None]
        if any(not self._domains_match(claim.domain, record.domain) for record in evidence):
            return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
        if claim.domain.casefold() in {"requirements", "visa", "safety"} and not all(
            record.official_source for record in evidence
        ):
            return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
        now = datetime.now(UTC)
        freshness_scores: list[float] = []
        authority_scores: list[float] = []
        quality_scores: list[float] = []
        estimated = False
        for record in evidence:
            status = record.provider_status.casefold().replace("-", "_")
            if status in self.UNSUPPORTED_STATUSES:
                return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
            if record.expires_at is not None:
                expires = record.expires_at
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=UTC)
                if expires <= now:
                    return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
            if record.fetched_at is not None:
                fetched = record.fetched_at
                if fetched.tzinfo is None:
                    fetched = fetched.replace(tzinfo=UTC)
                age_seconds = max(0.0, (now - fetched).total_seconds())
                threshold = self.freshness_seconds.get(claim.domain.casefold(), 24 * 3600)
                if age_seconds > threshold:
                    return self._result(claim, ClaimStatus.UNSUPPORTED, 0.0)
                freshness_scores.append(max(0.0, 1.0 - age_seconds / max(1, threshold)))
            else:
                freshness_scores.append(1.0)
            if status in self.ESTIMATE_STATUSES or record.price_or_availability:
                estimated = True
            authority = record.authority.casefold().replace("-", "_")
            authority_scores.append(self.AUTHORITY_SCORES.get(authority, 0.4))
            quality = record.quality_score if record.quality_score is not None else 0.5
            quality_scores.append(max(0.0, min(1.0, quality)))
        distinct_sources = {
            record.provider_id or record.authority.casefold() for record in evidence
        }
        if len(evidence) == 1 and evidence[0].quality_score is not None:
            confidence = evidence[0].quality_score * freshness_scores[0]
        else:
            corroboration = min(1.0, 0.75 + 0.1 * max(0, len(distinct_sources) - 1))
            confidence = (
                min(authority_scores) * min(freshness_scores) * min(quality_scores) * corroboration
            )
        status = ClaimStatus.ESTIMATE if estimated else ClaimStatus.VERIFIED_SOURCE_FACT
        return self._result(claim, status, confidence)
