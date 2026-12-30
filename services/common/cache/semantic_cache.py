"""Enterprise Semantic Cache Manager for TravelBrain AI.
Implements 4-Gate Governance:
1. Documented Threat Model (Security checks, prompt injection defense, claim attribution)
2. User and Multi-Tenant Isolation (PGvector RLS, metadata pre-filtering, user preference fingerprinting)
3. Multi-Domain Composite TTL & Invalidation Engine (DomainTTL decay, event-driven purge)
4. Measured Baseline, Shadow Audit & Telemetry Integration.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from services.common.ai_trust.claims import (
    Claim,
    ClaimStatus,
    EvidenceRecord,
)
from services.common.pii_redactor import redact_pii
from services.common.providers.cache import CacheKeyManager, DomainTTL

logger = logging.getLogger("travelbrain.cache.semantic")


@dataclass(frozen=True)
class SemanticCacheKey:
    """Tenant-isolated, user-fingerprinted semantic cache lookup key."""

    tenant_id: str
    user_id: str
    preference_hash: str
    prompt_version_id: str
    query_text: str

    def to_lookup_filter(self) -> dict[str, Any]:
        """Builds strict pre-index metadata filter for vector search isolation."""
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "preference_hash": self.preference_hash,
            "prompt_version_id": self.prompt_version_id,
        }


@dataclass
class CachedItineraryPayload:
    """Serialized itinerary payload preserving claim attribution and evidence metadata."""

    itinerary_id: str
    tenant_id: str
    user_id: str
    query_text: str
    synthesized_text: str
    claims: list[dict[str, Any]]
    evidence_records: list[dict[str, Any]]
    created_at_iso: str
    min_expires_at_iso: str
    cosine_similarity_score: float = 0.0
    schema_version: str = "1.0"
    warnings: list[str] = field(default_factory=list)

    def is_fresh(self, now: datetime | None = None) -> bool:
        """Evaluates whether all underlying evidence records remain within valid TTL windows."""
        ref_time = now or datetime.now(UTC)
        try:
            expires_at = datetime.fromisoformat(self.min_expires_at_iso)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            return ref_time < expires_at
        except (ValueError, TypeError):
            return False


@dataclass
class VectorSearchResult:
    """Vector search match result with similarity score."""

    cache_id: str
    score: float
    metadata: dict[str, Any]


class EmbeddingProvider(ABC):
    """Abstract interface for generating vector embeddings."""

    @abstractmethod
    async def generate_embedding(self, text: str) -> list[float]:
        """Generate normalized floating-point embedding vector for input text."""
        ...


class LocalEmbeddingProvider(EmbeddingProvider):
    """Deterministic 1536-dim embedding generator for testing and offline execution."""

    def __init__(self, dimension: int = 1536) -> None:
        self.dimension = dimension

    async def generate_embedding(self, text: str) -> list[float]:
        """Generates a deterministic L2-normalized vector embedding based on text hash and token trigrams."""
        clean_text = text.strip().lower()
        raw_vector = [0.0] * self.dimension
        # Seed vector components from SHA-512 chunks
        h = hashlib.sha512(clean_text.encode("utf-8")).digest()
        for i in range(min(self.dimension, len(h))):
            raw_vector[i] += float(h[i]) / 255.0
        # Token-level trigram feature projections
        words = clean_text.split()
        for idx, word in enumerate(words):
            w_hash = int(hashlib.md5(word.encode("utf-8")).hexdigest(), 16)
            dim_idx = w_hash % self.dimension
            raw_vector[dim_idx] += (idx + 1) * 0.1
        # L2 normalize
        norm = math.sqrt(sum(v * v for v in raw_vector))
        if norm > 0:
            return [v / norm for v in raw_vector]
        return [1.0 / math.sqrt(self.dimension)] * self.dimension


class VectorStoreAdapter(ABC):
    """Abstract vector store adapter for tenant-isolated vector caching."""

    @abstractmethod
    async def search(
        self,
        vector: list[float],
        filter_metadata: dict[str, Any],
        top_k: int = 1,
        min_score: float = 0.95,
    ) -> list[VectorSearchResult]:
        """Search vector index with strict pre-filtering metadata."""
        ...

    @abstractmethod
    async def upsert(
        self,
        tenant_id: str,
        vector: list[float],
        metadata: dict[str, Any],
    ) -> str:
        """Insert or update vector entry with metadata payload."""
        ...

    @abstractmethod
    async def delete_by_filter(self, filter_metadata: dict[str, Any]) -> int:
        """Delete vector entries matching metadata filter."""
        ...


class InMemoryVectorStoreAdapter(VectorStoreAdapter):
    """In-memory vector store with cosine similarity for fast offline execution and unit testing."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=False))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(y * y for y in b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    async def search(
        self,
        vector: list[float],
        filter_metadata: dict[str, Any],
        top_k: int = 1,
        min_score: float = 0.95,
    ) -> list[VectorSearchResult]:
        results: list[VectorSearchResult] = []
        for cache_id, entry in self._store.items():
            metadata = entry["metadata"]
            # Enforce strict pre-filtering match
            match = all(metadata.get(k) == v for k, v in filter_metadata.items())
            if not match:
                continue
            score = self._cosine_similarity(vector, entry["vector"])
            if score >= min_score:
                results.append(
                    VectorSearchResult(cache_id=cache_id, score=score, metadata=metadata)
                )
        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]

    async def upsert(
        self,
        tenant_id: str,
        vector: list[float],
        metadata: dict[str, Any],
    ) -> str:
        cache_id = str(metadata.get("cache_id") or f"cache_{uuid.uuid4().hex[:12]}")
        self._store[cache_id] = {
            "tenant_id": tenant_id,
            "vector": vector,
            "metadata": {**metadata, "cache_id": cache_id},
        }
        return cache_id

    async def delete_by_filter(self, filter_metadata: dict[str, Any]) -> int:
        to_delete: list[str] = []
        for cache_id, entry in self._store.items():
            meta = entry["metadata"]
            if all(meta.get(k) == v for k, v in filter_metadata.items()):
                to_delete.append(cache_id)
        for cid in to_delete:
            del self._store[cid]
        return len(to_delete)


class PgvectorStoreAdapter(VectorStoreAdapter):
    """PostgreSQL Pgvector store adapter with Row-Level Security integration."""

    def __init__(self, db_pool: Any = None) -> None:
        self.db_pool = db_pool

    async def search(
        self,
        vector: list[float],
        filter_metadata: dict[str, Any],
        top_k: int = 1,
        min_score: float = 0.95,
    ) -> list[VectorSearchResult]:
        from services.common.db_repositories.connections import get_tenant_conn

        tenant_id = str(filter_metadata.get("tenant_id", "default"))
        vector_str = "[" + ",".join(str(v) for v in vector) + "]"
        async with get_tenant_conn(tenant_id, service_name="semantic_cache") as conn:
            if not conn:
                return []
            async with conn.cursor() as cur:
                query = """
                    SELECT cache_id, 1 - (query_vector <=> %s::vector) AS similarity, response_json
                    FROM tenant_iso_semantic_cache
                    WHERE tenant_id = %s
                      AND user_id = %s
                      AND preference_hash = %s
                      AND prompt_version_id = %s
                      AND min_expires_at > NOW()
                      AND 1 - (query_vector <=> %s::vector) >= %s
                    ORDER BY similarity DESC
                    LIMIT %s;
                """
                await cur.execute(
                    query,
                    (
                        vector_str,
                        tenant_id,
                        filter_metadata.get("user_id"),
                        filter_metadata.get("preference_hash"),
                        filter_metadata.get("prompt_version_id"),
                        vector_str,
                        min_score,
                        top_k,
                    ),
                )
                rows = await cur.fetchall()
                results: list[VectorSearchResult] = []
                for row in rows:
                    cid, score, resp_json = row
                    payload_dict = (
                        json.loads(resp_json) if isinstance(resp_json, str) else resp_json
                    )
                    results.append(
                        VectorSearchResult(
                            cache_id=str(cid),
                            score=float(score),
                            metadata={"payload": payload_dict, "cache_id": str(cid)},
                        )
                    )
                return results

    async def upsert(
        self,
        tenant_id: str,
        vector: list[float],
        metadata: dict[str, Any],
    ) -> str:
        from services.common.db_repositories.connections import get_tenant_conn

        cache_id = str(metadata.get("cache_id") or str(uuid.uuid4()))
        vector_str = "[" + ",".join(str(v) for v in vector) + "]"
        payload = metadata.get("payload", {})
        expires_at = str(metadata.get("min_expires_at") or datetime.now(UTC).isoformat())
        async with get_tenant_conn(tenant_id, service_name="semantic_cache") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    query = """
                        INSERT INTO tenant_iso_semantic_cache (
                            cache_id, tenant_id, user_id, preference_hash,
                            prompt_version_id, destination_geohash, query_text,
                            query_vector, response_json, min_expires_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector, %s::jsonb, %s::timestamptz)
                        ON CONFLICT (cache_id) DO UPDATE SET
                            response_json = EXCLUDED.response_json,
                            min_expires_at = EXCLUDED.min_expires_at;
                    """
                    await cur.execute(
                        query,
                        (
                            cache_id,
                            tenant_id,
                            str(metadata.get("user_id", "")),
                            str(metadata.get("preference_hash", "")),
                            str(metadata.get("prompt_version_id", "v2.4")),
                            str(metadata.get("destination_geohash", "global")),
                            str(metadata.get("query_text", "")),
                            vector_str,
                            json.dumps(payload),
                            expires_at,
                        ),
                    )
        return cache_id

    async def delete_by_filter(self, filter_metadata: dict[str, Any]) -> int:
        from services.common.db_repositories.connections import get_tenant_conn

        tenant_id = str(filter_metadata.get("tenant_id", "default"))
        async with get_tenant_conn(tenant_id, service_name="semantic_cache") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if "user_id" in filter_metadata:
                        await cur.execute(
                            "DELETE FROM tenant_iso_semantic_cache WHERE tenant_id=%s AND user_id=%s",
                            (tenant_id, filter_metadata["user_id"]),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM tenant_iso_semantic_cache WHERE tenant_id=%s",
                            (tenant_id,),
                        )
                    return int(cur.rowcount or 0)
        return 0


class SemanticCacheManager:
    """Governance-Enforced Enterprise Semantic Cache Engine.
    Coordinates 4-Gate verification, multi-tenant vector lookup, composite TTL
    decay, and telemetry instrumentation.
    """

    def __init__(
        self,
        vector_store: VectorStoreAdapter | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        similarity_threshold: float = 0.95,
        enabled: bool = False,
        shadow_mode: bool = True,
    ) -> None:
        self.vector_store = vector_store or InMemoryVectorStoreAdapter()
        self.embedding_provider = embedding_provider or LocalEmbeddingProvider()
        self.similarity_threshold = similarity_threshold
        self.enabled = enabled
        self.shadow_mode = shadow_mode

    @staticmethod
    def compute_preference_hash(preferences: dict[str, Any] | None) -> str:
        """Computes SHA-256 fingerprint of normalized user preferences."""
        if not preferences:
            return "0" * 64
        serialized = json.dumps(preferences, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def build_cache_key(
        self,
        tenant_id: str,
        user_id: str,
        raw_query: str,
        preferences: dict[str, Any] | None = None,
        prompt_version_id: str = "v2.4",
    ) -> SemanticCacheKey:
        """Constructs scrubbed, tenant-isolated semantic cache key."""
        clean_query = redact_pii(raw_query).strip().lower()
        pref_hash = self.compute_preference_hash(preferences)
        return SemanticCacheKey(
            tenant_id=tenant_id,
            user_id=user_id,
            preference_hash=pref_hash,
            prompt_version_id=prompt_version_id,
            query_text=clean_query,
        )

    def evaluate_gate_1_security_bypass(
        self,
        tenant_id: str,
        security_tier: str = "STANDARD",
        has_corporate_discount: bool = False,
        active_travel_advisories: bool = False,
        cache_control_no_cache: bool = False,
        force_live: bool = False,
    ) -> tuple[bool, str]:
        """Gate 1: Evaluate Threat Model security bypass rules.
        Returns (is_bypassed, reason_code).
        """
        if force_live or cache_control_no_cache:
            return True, "EXPLICIT_NO_CACHE_HEADER"
        if security_tier.upper() in ("STRICT", "HIGH_COMPLIANCE"):
            return True, f"SECURITY_TIER_BYPASS_{security_tier.upper()}"
        if has_corporate_discount:
            return True, "CORPORATE_DISCOUNT_REALTIME_REQUIRED"
        if active_travel_advisories:
            return True, "SAFETY_ADVISORY_REALTIME_REQUIRED"
        return False, "CLEARED"

    async def lookup(
        self,
        cache_key: SemanticCacheKey,
        security_tier: str = "STANDARD",
        has_corporate_discount: bool = False,
        active_travel_advisories: bool = False,
        force_live: bool = False,
    ) -> CachedItineraryPayload | None:
        """Executes Gate-Checked Vector Cache Lookup.
        Returns cached payload if security checks pass, similarity >= threshold, and
        data is fresh.
        """
        # Gate 1: Security & Feature Flag Check
        bypassed, reason = self.evaluate_gate_1_security_bypass(
            tenant_id=cache_key.tenant_id,
            security_tier=security_tier,
            has_corporate_discount=has_corporate_discount,
            active_travel_advisories=active_travel_advisories,
            force_live=force_live,
        )
        if bypassed:
            logger.info(
                "Semantic cache bypass for tenant %s: %s",
                cache_key.tenant_id,
                reason,
            )
            return None
        if not self.enabled and not self.shadow_mode:
            return None
        # Generate Query Embedding
        query_vector = await self.embedding_provider.generate_embedding(cache_key.query_text)
        # Gate 2: Multi-Tenant & User-Scoped Vector Search
        search_filter = cache_key.to_lookup_filter()
        results = await self.vector_store.search(
            vector=query_vector,
            filter_metadata=search_filter,
            top_k=1,
            min_score=self.similarity_threshold,
        )
        if not results:
            return None
        match = results[0]
        payload_data = match.metadata["payload"]
        cached_payload = CachedItineraryPayload(**payload_data)
        cached_payload.cosine_similarity_score = match.score
        # Gate 3: Composite TTL Freshness Verification
        if not cached_payload.is_fresh():
            logger.info(
                "Semantic cache match expired for tenant %s. Invalidating.",
                cache_key.tenant_id,
            )
            await self.vector_store.delete_by_filter({"cache_id": match.cache_id})
            return None
        # Gate 3.1: Preserved Claim Attribution Validation
        if cached_payload.claims:
            for claim_dict in cached_payload.claims:
                st = claim_dict.get("status")
                if st in (
                    ClaimStatus.UNSUPPORTED.value,
                    ClaimStatus.CONFLICTED.value,
                ):
                    logger.warning(
                        "Cached payload contains invalid claim status %s; bypassing.", st
                    )
                    return None
        # Gate 4: Telemetry Audit
        logger.info(
            "Semantic cache HIT (Score: %.4f, Shadow: %s) for tenant %s",
            match.score,
            self.shadow_mode,
            cache_key.tenant_id,
        )
        return cached_payload

    def calculate_composite_ttl(
        self,
        evidence_records: Sequence[EvidenceRecord | dict[str, Any]],
        now: datetime | None = None,
    ) -> int:
        """Pillar 3: Calculates strict composite TTL for an itinerary based on the minimum remaining lifespan of underlying domain evidence."""
        ref_time = now or datetime.now(UTC)
        min_remaining_seconds = float(DomainTTL.DEFAULT)
        for rec in evidence_records:
            if isinstance(rec, EvidenceRecord):
                domain = rec.domain
                fetched_at = rec.fetched_at
            else:
                domain = str(rec.get("domain", "default"))
                fetched_at_raw = rec.get("fetched_at")
                if isinstance(fetched_at_raw, datetime):
                    fetched_at = fetched_at_raw
                elif isinstance(fetched_at_raw, str) and fetched_at_raw:
                    try:
                        fetched_at = datetime.fromisoformat(fetched_at_raw)
                    except ValueError:
                        fetched_at = None
                else:
                    fetched_at = None
            d_ttl = CacheKeyManager.get_default_ttl(domain)
            if fetched_at:
                if fetched_at.tzinfo is None:
                    fetched_at = fetched_at.replace(tzinfo=UTC)
                elapsed = (ref_time - fetched_at).total_seconds()
                remaining = max(0.0, float(d_ttl) - elapsed)
            else:
                remaining = float(d_ttl)
            min_remaining_seconds = min(min_remaining_seconds, remaining)
        return max(60, int(min_remaining_seconds))

    async def store(
        self,
        cache_key: SemanticCacheKey,
        synthesized_text: str,
        claims: Sequence[Claim | dict[str, Any]],
        evidence_records: Sequence[EvidenceRecord | dict[str, Any]],
        warnings: list[str] | None = None,
    ) -> bool:
        """Stores validated itinerary payload in vector index with strict composite TTL decay."""
        # Refuse caching if claims contain UNSUPPORTED or CONFLICTED items
        for c in claims:
            st = c.status.value if isinstance(c, Claim) else c.get("status")
            if st in (ClaimStatus.UNSUPPORTED.value, ClaimStatus.CONFLICTED.value):
                logger.warning(
                    "Refusing to cache itinerary with %s claims for tenant %s",
                    st,
                    cache_key.tenant_id,
                )
                return False
        now = datetime.now(UTC)
        min_ttl_seconds = self.calculate_composite_ttl(evidence_records, now=now)
        expires_at_dt = datetime.fromtimestamp(now.timestamp() + min_ttl_seconds, UTC)
        claims_serialized = [asdict(c) if isinstance(c, Claim) else c for c in claims]
        evidence_serialized = [
            asdict(e) if isinstance(e, EvidenceRecord) else e for e in evidence_records
        ]
        cache_id = f"cache_{hashlib.md5(f'{cache_key.tenant_id}:{cache_key.query_text}:{now.isoformat()}'.encode()).hexdigest()[:16]}"
        payload = CachedItineraryPayload(
            itinerary_id=f"itin_{uuid.uuid4().hex[:12]}",
            tenant_id=cache_key.tenant_id,
            user_id=cache_key.user_id,
            query_text=cache_key.query_text,
            synthesized_text=synthesized_text,
            claims=claims_serialized,
            evidence_records=evidence_serialized,
            created_at_iso=now.isoformat(),
            min_expires_at_iso=expires_at_dt.isoformat(),
            warnings=warnings or [],
        )
        query_vector = await self.embedding_provider.generate_embedding(cache_key.query_text)
        await self.vector_store.upsert(
            tenant_id=cache_key.tenant_id,
            vector=query_vector,
            metadata={
                "cache_id": cache_id,
                **cache_key.to_lookup_filter(),
                "query_text": cache_key.query_text,
                "payload": asdict(payload),
                "min_expires_at": expires_at_dt.isoformat(),
            },
        )
        logger.info(
            "Cached semantic itinerary %s for tenant %s (Composite TTL: %ds)",
            cache_id,
            cache_key.tenant_id,
            min_ttl_seconds,
        )
        return True

    async def invalidate_tenant(self, tenant_id: str) -> int:
        """Purges all semantic vector cache entries for a specific tenant."""
        count = await self.vector_store.delete_by_filter({"tenant_id": tenant_id})
        logger.info(
            "Invalidated %d semantic cache entries for tenant %s",
            count,
            tenant_id,
        )
        return count

    async def invalidate_user(self, tenant_id: str, user_id: str) -> int:
        """Purges all semantic vector cache entries for a specific user within a tenant."""
        count = await self.vector_store.delete_by_filter(
            {"tenant_id": tenant_id, "user_id": user_id}
        )
        logger.info(
            "Invalidated %d semantic cache entries for tenant %s user %s",
            count,
            tenant_id,
            user_id,
        )
        return count

    async def invalidate_prompt_version(self, prompt_version_id: str) -> int:
        """Purges semantic vector cache entries matching an outdated prompt version."""
        count = await self.vector_store.delete_by_filter({"prompt_version_id": prompt_version_id})
        logger.info(
            "Invalidated %d semantic cache entries for prompt version %s",
            count,
            prompt_version_id,
        )
        return count
