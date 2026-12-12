"""
Normalizer for Travel Requirements & Destination Safety (Phase 5.6 - Step 21 & 22).
Parses provider payloads into normalized jurisdiction-aware requirement records,
deduplicates emergency contacts, handles missing nationality inputs, and enforces
conflict warning notes.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from services.common.provider_models import (
    EmergencyContact,
    RequirementRecord,
    RequirementType,
    SourceAuthority,
)
from services.requirements_service.contracts import (
    RequirementsResearchPayload,
    ResultStatus,
)
from services.requirements_service.source_policy import (
    apply_disclaimers,
    detect_and_resolve_conflicts,
    evaluate_source_authority,
    is_record_stale,
    sanitize_safety_content,
)

COUNTRY_CODE_MAP = {
    "JAPAN": "JP",
    "UNITED STATES": "US",
    "USA": "US",
    "FRANCE": "FR",
    "GERMANY": "DE",
    "UNITED KINGDOM": "GB",
    "UK": "GB",
    "THAILAND": "TH",
    "SINGAPORE": "SG",
    "UNITED ARAB EMIRATES": "AE",
    "UAE": "AE",
    "ITALY": "IT",
    "SPAIN": "ES",
    "CANADA": "CA",
    "AUSTRALIA": "AU",
}


def normalize_jurisdiction(country: str | None) -> str:
    """Standardizes destination or origin country into 2-letter ISO code or uppercase string."""
    if not country:
        return "GLOBAL"
    cleaned = country.strip().upper()
    return COUNTRY_CODE_MAP.get(cleaned, cleaned[:3] if len(cleaned) > 3 else cleaned)


class RequirementsNormalizer:
    """Normalizes raw multi-provider data into structured jurisdiction-aware payloads."""

    def normalize(
        self,
        raw_data: Any,
        provider_id: str,
        destination: str,
        origin_nationality: str | None = None,
        origin_residency: str | None = None,
        transit_country: str | None = None,
        travel_dates: str | None = None,
    ) -> RequirementsResearchPayload:
        dest_code = normalize_jurisdiction(destination)
        transit_code = (
            normalize_jurisdiction(transit_country) if transit_country else None
        )
        origin_code = (
            normalize_jurisdiction(origin_nationality) if origin_nationality else None
        )

        nationality_supplied = bool(origin_nationality and origin_nationality.strip())
        initial_status = (
            ResultStatus.LIVE
            if nationality_supplied
            else ResultStatus.NATIONALITY_NOT_SUPPLIED
        )

        payload = RequirementsResearchPayload(
            destination=dest_code,
            origin_nationality=origin_code if nationality_supplied else None,
            origin_nationality_supplied=nationality_supplied,
            transit_country=transit_code,
            status=initial_status,
            provider_id=provider_id,
        )

        # Handle string or dict raw_data
        data_dict: dict[str, Any] = {}
        if isinstance(raw_data, str):
            try:
                data_dict = json.loads(raw_data)
            except Exception:
                data_dict = {"summary": raw_data}
        elif isinstance(raw_data, dict):
            data_dict = raw_data

        # Determine default authority level
        default_auth = (
            SourceAuthority.COMMERCIAL_API
            if provider_id in ("orizn_visa_mcp", "departi_mcp", "sabre_visa_mcp")
            else (
                SourceAuthority.OFFICIAL
                if provider_id in ("travel_advisory_mcp", "official_gov_web_mcp")
                else SourceAuthority.WEB_SEARCH
            )
        )

        now_iso = datetime.now(UTC).isoformat()

        # Parse Entry Rules (Visa, Passport, Restrictions)
        raw_entry = (
            data_dict.get("entry_rules")
            or data_dict.get("visa_rules")
            or data_dict.get("visa")
        )
        if raw_entry:
            if isinstance(raw_entry, list):
                for item in raw_entry:
                    rec = self._build_record(
                        item,
                        dest_code,
                        origin_code,
                        RequirementType.VISA,
                        default_auth,
                        now_iso,
                        nationality_supplied,
                    )
                    payload.entry_rules.append(rec)
            elif isinstance(raw_entry, (dict, str)):
                rec = self._build_record(
                    raw_entry,
                    dest_code,
                    origin_code,
                    RequirementType.VISA,
                    default_auth,
                    now_iso,
                    nationality_supplied,
                )
                payload.entry_rules.append(rec)

        # Fallback default entry rule if empty
        if not payload.entry_rules and "summary" in data_dict and data_dict["summary"]:
            summary_text = (
                data_dict["summary"]
                if nationality_supplied
                else f"General entry rules for destination {dest_code} (Nationality not supplied)."
            )
            rec = RequirementRecord(
                record_id=f"req_entry_{uuid.uuid4().hex[:8]}",
                origin_nationality=origin_code if nationality_supplied else None,
                origin_residency=origin_residency,
                destination_jurisdiction=dest_code,
                transit_jurisdiction=transit_code,
                requirement_type=RequirementType.VISA,
                summary=summary_text,
                issuing_authority=data_dict.get(
                    "issuing_authority", "Embassy / Immigration Portal"
                ),
                source_authority=default_auth,
                retrieved_at=now_iso,
            )
            payload.entry_rules.append(rec)

        # Parse Transit Visa Rules
        raw_transit = data_dict.get("transit_visa_rules") or data_dict.get(
            "transit_visa"
        )
        if raw_transit:
            if isinstance(raw_transit, list):
                for item in raw_transit:
                    rec = self._build_record(
                        item,
                        dest_code,
                        origin_code,
                        RequirementType.TRANSIT_VISA,
                        default_auth,
                        now_iso,
                        nationality_supplied,
                        transit_code,
                    )
                    payload.transit_visa_rules.append(rec)
            elif isinstance(raw_transit, (dict, str)):
                rec = self._build_record(
                    raw_transit,
                    dest_code,
                    origin_code,
                    RequirementType.TRANSIT_VISA,
                    default_auth,
                    now_iso,
                    nationality_supplied,
                    transit_code,
                )
                payload.transit_visa_rules.append(rec)

        # Parse Travel Advisories
        raw_advisories = (
            data_dict.get("advisories")
            or data_dict.get("safety_advisories")
            or data_dict.get("advisory")
        )
        if raw_advisories:
            if isinstance(raw_advisories, list):
                for item in raw_advisories:
                    rec = self._build_record(
                        item,
                        dest_code,
                        origin_code,
                        RequirementType.TRAVEL_ADVISORY,
                        SourceAuthority.OFFICIAL,
                        now_iso,
                        True,
                    )
                    payload.advisories.append(rec)
            elif isinstance(raw_advisories, (dict, str)):
                rec = self._build_record(
                    raw_advisories,
                    dest_code,
                    origin_code,
                    RequirementType.TRAVEL_ADVISORY,
                    SourceAuthority.OFFICIAL,
                    now_iso,
                    True,
                )
                payload.advisories.append(rec)

        # Parse Health Guidance
        raw_health = data_dict.get("health_guidance") or data_dict.get("health")
        if raw_health:
            if isinstance(raw_health, list):
                for item in raw_health:
                    rec = self._build_record(
                        item,
                        dest_code,
                        origin_code,
                        RequirementType.HEALTH_GUIDANCE,
                        SourceAuthority.OFFICIAL,
                        now_iso,
                        True,
                    )
                    payload.health_guidance.append(rec)
            elif isinstance(raw_health, (dict, str)):
                rec = self._build_record(
                    raw_health,
                    dest_code,
                    origin_code,
                    RequirementType.HEALTH_GUIDANCE,
                    SourceAuthority.OFFICIAL,
                    now_iso,
                    True,
                )
                payload.health_guidance.append(rec)

        # Parse Emergency Contacts & Deduplicate
        raw_contacts = data_dict.get("emergency_contacts") or data_dict.get("contacts")
        if raw_contacts and isinstance(raw_contacts, list):
            seen_keys: set[tuple[str, str, str]] = set()
            for c in raw_contacts:
                if isinstance(c, dict):
                    c_id = c.get("contact_id", f"contact_{uuid.uuid4().hex[:6]}")
                    stype = c.get("service_type", "police").lower()
                    phone = c.get("phone_number", "112 / 911")
                    juris = c.get("jurisdiction", dest_code).upper()
                    key = (dest_code, juris, stype)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        payload.emergency_contacts.append(
                            EmergencyContact(
                                contact_id=c_id,
                                country_code=dest_code,
                                jurisdiction=juris,
                                service_type=stype,
                                phone_number=phone,
                                notes=c.get("notes"),
                                source_url=c.get("source_url"),
                                is_official=True,
                            )
                        )

        # Parse Local Laws
        raw_laws = data_dict.get("local_laws") or data_dict.get("laws")
        if raw_laws:
            if isinstance(raw_laws, list):
                for item in raw_laws:
                    rec = self._build_record(
                        item,
                        dest_code,
                        origin_code,
                        RequirementType.LOCAL_LAW,
                        default_auth,
                        now_iso,
                        True,
                    )
                    payload.local_laws.append(rec)
            elif isinstance(raw_laws, (dict, str)):
                rec = self._build_record(
                    raw_laws,
                    dest_code,
                    origin_code,
                    RequirementType.LOCAL_LAW,
                    default_auth,
                    now_iso,
                    True,
                )
                payload.local_laws.append(rec)

        # Check freshness on all records
        all_records = (
            payload.entry_rules
            + payload.transit_visa_rules
            + payload.advisories
            + payload.health_guidance
            + payload.local_laws
        )
        for r in all_records:
            is_record_stale(r)

        # Detect conflicts and attach warning notes
        all_entry_transit = (
            payload.entry_rules + payload.transit_visa_rules + payload.advisories
        )
        _, conflicts = detect_and_resolve_conflicts(all_entry_transit)
        payload.conflict_warnings = conflicts

        # Apply Legal/Medical Disclaimers
        apply_disclaimers(payload)

        return payload

    def _build_record(
        self,
        item: Any,
        dest_code: str,
        origin_code: str | None,
        req_type: RequirementType,
        default_auth: SourceAuthority,
        now_iso: str,
        nationality_supplied: bool,
        transit_code: str | None = None,
    ) -> RequirementRecord:
        if isinstance(item, str):
            cleaned = sanitize_safety_content(item)
            return RequirementRecord(
                record_id=f"rec_{uuid.uuid4().hex[:8]}",
                origin_nationality=origin_code if nationality_supplied else None,
                destination_jurisdiction=dest_code,
                transit_jurisdiction=transit_code,
                requirement_type=req_type,
                summary=cleaned,
                source_authority=default_auth,
                retrieved_at=now_iso,
            )

        summary = sanitize_safety_content(
            item.get("summary", item.get("text", "Official requirement guidance."))
        )
        url = item.get("official_source_url") or item.get("source_url")
        auth = evaluate_source_authority(url, default_auth)

        return RequirementRecord(
            record_id=item.get("record_id", f"rec_{uuid.uuid4().hex[:8]}"),
            origin_nationality=origin_code if nationality_supplied else None,
            origin_residency=item.get("origin_residency"),
            destination_jurisdiction=item.get("destination_jurisdiction", dest_code),
            transit_jurisdiction=item.get("transit_jurisdiction", transit_code),
            traveler_category=item.get("traveler_category", "tourist"),
            travel_dates=item.get("travel_dates"),
            requirement_type=req_type,
            summary=summary,
            conditions=item.get("conditions", []),
            issuing_authority=item.get("issuing_authority", "Border Authority"),
            official_source_url=url,
            source_authority=auth,
            published_at=item.get("published_at"),
            effective_at=item.get("effective_at"),
            expires_at=item.get("expires_at"),
            retrieved_at=item.get("retrieved_at", now_iso),
            last_verified_at=item.get("last_verified_at", now_iso),
            applicability_caveats=item.get("applicability_caveats", []),
            confidence=item.get("confidence", 1.0),
            disclaimer_required=True,
        )
