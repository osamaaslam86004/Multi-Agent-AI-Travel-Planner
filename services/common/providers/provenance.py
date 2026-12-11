"""
Provider Provenance Tracker, Payload Hashing, and Source Reference Bounding (Step 8).
"""

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from services.common.pii_redactor import redact_pii, sanitize_tool_output

logger = logging.getLogger("travelbrain.providers.provenance")


class ProvenanceRecord(BaseModel):
    """Normalized provider provenance record (Step 8).
    Stores payload hash and bounded source references without exposing secrets or unlimited raw responses.
    """

    provenance_id: str = Field(default_factory=lambda: f"prov_{uuid.uuid4().hex[:12]}")
    trip_id: str
    tenant_id: str = "default"
    provider_name: str
    domain: str
    fetch_status: str = "live"  # 'live', 'cached', 'degraded_fallback', 'stale'
    latency_ms: float | None = None
    raw_payload_hash: str | None = None
    bounded_source_reference: str | None = None
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_db_dict(self) -> dict[str, Any]:
        return {
            "provenance_id": self.provenance_id,
            "trip_id": self.trip_id,
            "tenant_id": self.tenant_id,
            "provider_name": self.provider_name,
            "domain": self.domain,
            "fetch_status": self.fetch_status,
            "latency_ms": self.latency_ms,
            "raw_payload_hash": self.raw_payload_hash,
            "fetched_at": self.fetched_at,
            "bounded_source_reference": self.bounded_source_reference,
        }


class ProvenanceTracker:
    """Manages payload hashing, source reference bounding, and db provenance recording (Step 8)."""

    @staticmethod
    def compute_payload_hash(raw_payload: Any) -> str:
        """Computes SHA-256 hash of raw payload (Step 8)."""
        if raw_payload is None:
            return hashlib.sha256(b"").hexdigest()
        if isinstance(raw_payload, dict):
            serialized = json.dumps(raw_payload, sort_keys=True)
        else:
            serialized = str(raw_payload)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    @staticmethod
    def create_provenance_record(
        trip_id: str,
        tenant_id: str,
        provider_name: str,
        domain: str,
        fetch_status: str = "live",
        latency_ms: float | None = None,
        raw_payload: Any = None,
        source_reference: str | None = None,
    ) -> ProvenanceRecord:
        """Builds a normalized ProvenanceRecord with hashed payload and bounded source references (Step 8)."""
        payload_hash = ProvenanceTracker.compute_payload_hash(raw_payload)

        # Bounded source reference (sanitized and capped at 500 chars)
        bounded_ref = None
        if source_reference:
            clean_ref = redact_pii(source_reference)
            bounded_ref = sanitize_tool_output(clean_ref, max_length=500)

        return ProvenanceRecord(
            trip_id=trip_id,
            tenant_id=tenant_id,
            provider_name=provider_name,
            domain=domain,
            fetch_status=fetch_status,
            latency_ms=latency_ms,
            raw_payload_hash=payload_hash,
            bounded_source_reference=bounded_ref,
        )

    @staticmethod
    async def record_provenance(prov_record: ProvenanceRecord) -> str:
        """Persists provenance record via db.db_record_provider_provenance (Step 8)."""
        from services.common.db import db_record_provider_provenance

        return await db_record_provider_provenance(prov_record.to_db_dict())

    @staticmethod
    async def get_trip_provenance(
        trip_id: str, tenant_id: str = "default"
    ) -> list[dict[str, Any]]:
        """Retrieves historical provider provenance rows for a trip (Step 8)."""
        from services.common.db import db_list_trip_provenance

        return await db_list_trip_provenance(trip_id=trip_id, tenant_id=tenant_id)


global_provenance_tracker = ProvenanceTracker()
