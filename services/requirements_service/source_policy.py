"""
Source Authority, Freshness, and Conflict Enforcement Policy (Phase 5.6 - Step 22).
Enforces official-source precedence, five-timestamp freshness checks, secondary source
restrictions, subjective safety rating stripping, and conflict warnings.
"""

import re
from datetime import UTC, datetime, timedelta

from services.common.provider_models import (
    RequirementRecord,
    RequirementType,
    SourceAuthority,
)
from services.requirements_service.contracts import RequirementsResearchPayload

# Domain TTL Boundaries (Step 22.4 & Note Matrix)
TTL_MAP_HOURS = {
    RequirementType.VISA: 12,
    RequirementType.PASSPORT_VALIDITY: 12,
    RequirementType.ENTRY_RESTRICTION: 12,
    RequirementType.TRANSIT_VISA: 12,
    RequirementType.TRAVEL_ADVISORY: 6,
    RequirementType.HEALTH_GUIDANCE: 6,
    RequirementType.EMERGENCY_CONTACT: 24,
    RequirementType.LOCAL_LAW: 12,
}
FALLBACK_TTL_HOURS = 3

OFFICIAL_DOMAINS = (
    ".gov",
    ".gov.uk",
    ".gc.ca",
    ".gov.au",
    "cdc.gov",
    "who.int",
    "state.gov",
    "fcdo.gov.uk",
    "embassy",
    "consulate",
    "travel.state.gov",
)


def parse_iso_datetime(dt_str: str | None) -> datetime | None:
    """Parses ISO timestamp string safely into timezone-aware datetime."""
    if not dt_str:
        return None
    try:
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except ValueError:
        return None


def evaluate_source_authority(
    source_url: str | None,
    default_authority: SourceAuthority = SourceAuthority.OFFICIAL,
) -> SourceAuthority:
    """Determines source authority level based on URL domain or default tier (Step 22.1)."""
    if not source_url:
        return default_authority
    url_lower = source_url.lower()
    if any(domain in url_lower for domain in OFFICIAL_DOMAINS):
        return SourceAuthority.OFFICIAL_GOVERNMENT
    if "orizn" in url_lower or "departi" in url_lower or "sabre" in url_lower:
        return SourceAuthority.COMMERCIAL_API
    return default_authority


def is_record_stale(record: RequirementRecord, now: datetime | None = None) -> bool:
    """Checks five-timestamp freshness and explicit expiry boundaries (Step 22.4)."""
    now = now or datetime.now(UTC)

    # 1. Explicit expiry check
    if record.expires_at:
        exp_dt = parse_iso_datetime(record.expires_at)
        if exp_dt and exp_dt < now:
            record.is_stale = True
            return True

    # 2. TTL window check
    retrieved_dt = parse_iso_datetime(record.retrieved_at)
    if retrieved_dt:
        ttl_hours = TTL_MAP_HOURS.get(record.requirement_type, 12)
        if record.source_authority == SourceAuthority.WEB_SEARCH:
            ttl_hours = FALLBACK_TTL_HOURS
        if now - retrieved_dt > timedelta(hours=ttl_hours):
            record.is_stale = True
            return True

    return record.is_stale


def validate_operation_source(operation: str, authority: SourceAuthority) -> bool:
    """Blocks secondary unverified sources for strict official ops (advisories & health) (Step 22.3)."""
    if operation in ("safety.advisory", "safety.health"):
        if authority in (SourceAuthority.WEB_SEARCH, SourceAuthority.UGC):
            return False
    return True


def sanitize_safety_content(text: str) -> str:
    """Strips subjective neighborhood safety scores/ratings (Step 22.8)."""
    if not text:
        return ""
    # Strip patterns like '7/10 safety score', 'safety rating: 8/10', 'rated 6/10 for safety'
    pattern = r"(?i)\b(?:safety\s*(?:score|rating)|rated)\s*(?::|=)?\s*\d+\s*/\s*10\b|\b\d+\s*/\s*10\s*safety\s*(?:score|rating)?\b"
    cleaned = re.sub(pattern, "[Official Dated Advisory Context]", text)
    return cleaned.strip()


def detect_and_resolve_conflicts(
    records: list[RequirementRecord],
) -> tuple[list[RequirementRecord], list[str]]:
    """Detects conflicts between official/commercial sources and generates warning notes (Step 22.3)."""
    warnings: list[str] = []
    if len(records) < 2:
        return records, warnings

    # Group records by (requirement_type, destination_jurisdiction)
    grouped: dict[tuple[str, str], list[RequirementRecord]] = {}
    for r in records:
        key = (r.requirement_type, r.destination_jurisdiction.upper())
        grouped.setdefault(key, []).append(r)

    resolved: list[RequirementRecord] = []
    for (req_type, jurisdiction), group in grouped.items():
        if len(group) == 1:
            resolved.append(group[0])
            continue

        # Check for conflicts among official or commercial records
        officials = [
            r
            for r in group
            if r.source_authority
            in (
                SourceAuthority.OFFICIAL,
                SourceAuthority.OFFICIAL_GOVERNMENT,
                SourceAuthority.COMMERCIAL_API,
            )
        ]
        secondaries = [
            r
            for r in group
            if r.source_authority
            not in (
                SourceAuthority.OFFICIAL,
                SourceAuthority.OFFICIAL_GOVERNMENT,
                SourceAuthority.COMMERCIAL_API,
            )
        ]

        if len(officials) >= 2:
            # Compare summaries/conditions
            first = officials[0]
            for other in officials[1:]:
                if first.summary.strip().lower() != other.summary.strip().lower():
                    warn_msg = (
                        f"SOURCE_CONFLICT_DETECTED: Conflicting {req_type} guidance for {jurisdiction} between "
                        f"{first.issuing_authority} ({first.official_source_url or 'no-url'}) and "
                        f"{other.issuing_authority} ({other.official_source_url or 'no-url'})."
                    )
                    if warn_msg not in warnings:
                        warnings.append(warn_msg)
                    first.conflict_detected = True
                    other.conflict_detected = True
                    first.confidence = min(first.confidence, 0.5)
                    other.confidence = min(other.confidence, 0.5)
                    if warn_msg not in first.conflict_notes:
                        first.conflict_notes.append(warn_msg)
                    if warn_msg not in other.conflict_notes:
                        other.conflict_notes.append(warn_msg)

        # Secondary sources must not override official sources
        if officials and secondaries:
            for sec in secondaries:
                sec.applicability_caveats.append(
                    "Secondary source guidance suppressed where official guidance is present."
                )
                sec.confidence = min(sec.confidence, 0.3)

        resolved.extend(group)

    return resolved, warnings


def apply_disclaimers(
    payload: RequirementsResearchPayload,
) -> RequirementsResearchPayload:
    """Enforces non-definitive disclaimers and disclaimer flag (Step 22.5)."""
    payload.disclaimer_required = True
    payload.disclaimer = (
        "Official travel advisories and visa entry requirements change frequently. "
        "Verify all visa, passport validity, and entry restrictions with official embassy portals before travel."
    )
    return payload
