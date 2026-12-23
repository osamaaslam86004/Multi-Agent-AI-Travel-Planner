from services.common.ai_trust.claims import Claim, ClaimStatus, ClaimValidator, EvidenceRecord
from services.synthesis_service.itinerary_contracts import ClaimContract, ItineraryDocument


def test_claims_require_existing_fresh_authoritative_evidence() -> None:
    validator = ClaimValidator(
        (EvidenceRecord("e1", "requirements", "LIVE", official_source=False),)
    )
    unsupported = validator.validate(Claim("c1", "Visa required", "requirements", ("missing",)))
    unofficial = validator.validate(Claim("c2", "Visa required", "requirements", ("e1",)))
    assert unsupported.status == ClaimStatus.UNSUPPORTED
    assert unofficial.status == ClaimStatus.UNSUPPORTED


def test_claim_conflict_and_estimate_status_are_deterministic() -> None:
    validator = ClaimValidator((EvidenceRecord("e", "flight", "ESTIMATED", quality_score=0.8),))
    estimate = validator.validate(Claim("c", "Fare estimate", "flight", ("e",)))
    conflict = validator.validate(
        Claim("c2", "Different times", "flight", ("e",), conflicts=("e2",))
    )
    assert estimate.status == ClaimStatus.ESTIMATE and estimate.confidence == 0.8
    assert conflict.status == ClaimStatus.CONFLICTED and conflict.confidence == 0.0


def test_itinerary_document_carries_claim_status_and_provenance_reference() -> None:
    document = ItineraryDocument(
        title="Trip",
        claims=[
            ClaimContract(
                claim_id="claim-1",
                text="Fare estimate",
                domain="flight",
                evidence_refs=["flight:provider-result"],
                status=ClaimStatus.ESTIMATE.value,
            )
        ],
    )
    assert document.claims[0].evidence_refs == ["flight:provider-result"]


def test_claim_reference_must_match_persisted_provenance_id() -> None:
    validator = ClaimValidator((EvidenceRecord("prov_123", "flight", "LIVE", quality_score=0.9),))
    valid = validator.validate(Claim("c1", "Depart 09:00", "flight", ("prov_123",)))
    spoofed = validator.validate(Claim("c2", "Depart 09:00", "flight", ("flight:provider-result",)))
    assert valid.status == ClaimStatus.VERIFIED_SOURCE_FACT
    assert spoofed.status == ClaimStatus.UNSUPPORTED
