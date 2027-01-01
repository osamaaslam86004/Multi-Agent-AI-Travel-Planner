"""Enterprise Semantic Cache Manager for TravelBrain AI.
Implements 4-Gate Governance:
1. Documented Threat Model (Security checks, prompt injection defense, claim attribution)
2. User and Multi-Tenant Isolation (PGvector RLS, metadata pre-filtering,
   user preference fingerprinting)
3. Multi-Domain Composite TTL & Invalidation Engine (DomainTTL decay, event-driven purge)
4. Measured Baseline, Shadow Audit & Telemetry Integration.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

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
    cache_entry_id: str | None = None
    schema_version: str = "1.0"
    warnings: list[str] = field(default_factory=list)

    def is_fresh(self, now: datetime | None = None) -> bool:
        """Evaluates whether all underlying evidence records remain within valid TTL windows."""
        ref_time = now or datetime.now(UTC)
        if ref_time.tzinfo is None:
            ref_time = ref_time.replace(tzinfo=UTC)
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


@dataclass
class ShadowTelemetryRecord:
    """Structured shadow evaluation record for comparing shadow candidate vs live output."""

    cache_id: str
    tenant_id: str
    user_id: str
    query_text: str
    cosine_similarity_score: float
    claim_parity_score: float
    text_similarity_score: float
    latency_saved_ms: float
    token_cost_saved_usd: float
    timestamp_iso: str
    pass_14day_benchmark: bool
    adjudicated_correct: bool | None = None
    unsupported_claim_delta_pct: float | None = None
    p99_latency_ms: float | None = None
    token_savings_pct: float | None = None


class EmbeddingProvider(ABC):
    """Abstract interface for generating vector embeddings."""

    @abstractmethod
    async def generate_embedding(self, text: str) -> list[float]:
        """Generate normalized floating-point embedding vector for input text."""
        ...


class LocalEmbeddingProvider(EmbeddingProvider):
    """Deterministic 1536-dim embedding generator for testing and offline execution."""

    def __init__(self, dimension: int = 1536) -> None:
        if dimension <= 0:
            raise ValueError("Embedding dimension must be positive")
        self.dimension = dimension

    async def generate_embedding(self, text: str) -> list[float]:
        """Generate a deterministic L2-normalized hash/trigram vector for tests."""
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


class ProductionEmbeddingProvider(EmbeddingProvider):
    """Gemini-embedding-001 or OpenAI-compatible remote embedding client; never substitutes fake embeddings."""

    def __init__(
        self,
        model_name: str = "gemini-embedding-001",
        dimension: int = 1536,
        api_base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if dimension <= 0 or timeout_seconds <= 0:
            raise ValueError("Embedding dimension and timeout must be positive")
        self.model_name = model_name
        self.dimension = dimension
        self.api_base_url = (
            api_base_url
            or os.getenv("SEMANTIC_CACHE_EMBEDDING_API_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta/openai"
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.getenv("SEMANTIC_CACHE_EMBEDDING_API_KEY")
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("OPENAI_API_KEY")
        )
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    async def generate_embedding(self, text: str) -> list[float]:
        """Request a real embedding and validate its shape and numeric contents."""
        if not self.api_key:
            raise RuntimeError("Semantic embedding API credentials are not configured")
        if not text.strip():
            raise ValueError("Embedding input cannot be empty")

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds, transport=self.transport
        ) as client:
            response = await client.post(
                f"{self.api_base_url}/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model_name, "input": text, "dimensions": self.dimension},
            )
            response.raise_for_status()
            payload = response.json()

        try:
            vector = payload["data"][0]["embedding"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Embedding provider returned an invalid response shape") from exc

        if (
            not isinstance(vector, list)
            or len(vector) != self.dimension
            or any(
                not isinstance(value, (int, float)) or not math.isfinite(value) for value in vector
            )
        ):
            raise ValueError(
                f"Embedding provider must return {self.dimension} finite numeric values"
            )

        # Ensure L2 normalization
        norm = math.sqrt(sum(float(v) * float(v) for v in vector))
        if norm > 0 and not math.isclose(norm, 1.0, rel_tol=1e-3):
            vector = [float(v) / norm for v in vector]
        else:
            vector = [float(v) for v in vector]

        return vector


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

    @abstractmethod
    async def delete_superseded_prompt_versions(
        self, tenant_id: str, active_prompt_version_id: str
    ) -> int:
        """Delete cache entries for a tenant whose prompt version is not active_prompt_version_id."""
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
        if top_k <= 0 or not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ValueError("top_k and min_score must be within valid bounds")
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
        if not vector or any(not math.isfinite(value) for value in vector):
            raise ValueError("Vector must contain finite values")
        cache_id = str(metadata.get("cache_id") or f"cache_{uuid.uuid4().hex}")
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

    async def delete_superseded_prompt_versions(
        self, tenant_id: str, active_prompt_version_id: str
    ) -> int:
        tid = tenant_id.strip()
        active_ver = active_prompt_version_id.strip()
        if not tid or not active_ver:
            raise ValueError("Tenant ID and active prompt version ID are required")
        to_delete: list[str] = []
        for cache_id, entry in self._store.items():
            meta = entry["metadata"]
            if meta.get("tenant_id") == tid and meta.get("prompt_version_id") != active_ver:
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

        tenant_id = str(filter_metadata.get("tenant_id", "")).strip()
        required_scope = ("tenant_id", "user_id", "preference_hash", "prompt_version_id")
        if any(not str(filter_metadata.get(field, "")).strip() for field in required_scope):
            raise ValueError("Tenant, user, preference, and prompt scope are required")
        if top_k <= 0 or not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ValueError("top_k and min_score must be within valid bounds")
        if len(vector) != 1536 or any(not math.isfinite(value) for value in vector):
            raise ValueError("Pgvector embeddings must contain 1536 finite values")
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
                    if not isinstance(payload_dict, dict):
                        logger.warning("Ignoring malformed semantic cache payload %s", cid)
                        continue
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

        if len(vector) != 1536 or any(not math.isfinite(value) for value in vector):
            raise ValueError("Pgvector embeddings must contain 1536 finite values")
        required_scope = ("user_id", "preference_hash", "prompt_version_id")
        if not tenant_id.strip() or any(
            not str(metadata.get(field, "")).strip() for field in required_scope
        ):
            raise ValueError("Tenant, user, preference, and prompt scope are required")
        metadata_tenant = metadata.get("tenant_id")
        if metadata_tenant is not None and str(metadata_tenant).strip() != tenant_id.strip():
            raise ValueError("Vector metadata tenant does not match write tenant")
        cache_id = str(metadata.get("cache_id") or str(uuid.uuid4()))
        vector_str = "[" + ",".join(str(v) for v in vector) + "]"
        payload = metadata.get("payload", {})
        expires_at = str(metadata.get("min_expires_at") or datetime.now(UTC).isoformat())
        async with get_tenant_conn(tenant_id, service_name="semantic_cache") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
                        (tenant_id, f"Tenant {tenant_id}"),
                    )
                    query = """
                        INSERT INTO tenant_iso_semantic_cache (
                            cache_id, tenant_id, user_id, preference_hash,
                            prompt_version_id, destination_geohash, query_text,
                            query_vector, response_json, min_expires_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s,
                            %s::vector, %s::jsonb, %s::timestamptz
                        )
                        ON CONFLICT (cache_id) DO UPDATE SET
                            tenant_id = EXCLUDED.tenant_id,
                            user_id = EXCLUDED.user_id,
                            preference_hash = EXCLUDED.preference_hash,
                            prompt_version_id = EXCLUDED.prompt_version_id,
                            destination_geohash = EXCLUDED.destination_geohash,
                            query_text = EXCLUDED.query_text,
                            query_vector = EXCLUDED.query_vector,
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

        tenant_id = str(filter_metadata.get("tenant_id", "")).strip()
        if not tenant_id:
            raise ValueError("Tenant scope is required for semantic cache deletion")
        allowed_columns = {"cache_id", "user_id", "prompt_version_id", "preference_hash"}
        predicates = ["tenant_id = %s"]
        values: list[Any] = [tenant_id]
        for column in sorted(allowed_columns):
            if column in filter_metadata:
                predicates.append(f"{column} = %s")
                values.append(filter_metadata[column])
        query = "DELETE FROM tenant_iso_semantic_cache WHERE " + " AND ".join(predicates)
        async with get_tenant_conn(tenant_id, service_name="semantic_cache") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(query, tuple(values))
                    return int(cur.rowcount or 0)
        return 0

    async def delete_superseded_prompt_versions(
        self, tenant_id: str, active_prompt_version_id: str
    ) -> int:
        from services.common.db_repositories.connections import get_tenant_conn

        tid = tenant_id.strip()
        active_ver = active_prompt_version_id.strip()
        if not tid or not active_ver:
            raise ValueError("Tenant ID and active prompt version ID are required")
        query = (
            "DELETE FROM tenant_iso_semantic_cache WHERE tenant_id = %s AND prompt_version_id != %s"
        )
        async with get_tenant_conn(tid, service_name="semantic_cache") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(query, (tid, active_ver))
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
        if not math.isfinite(similarity_threshold) or not -1.0 <= similarity_threshold <= 1.0:
            raise ValueError("Similarity threshold must be between -1.0 and 1.0")
        self.similarity_threshold = similarity_threshold
        self.enabled = enabled
        self.shadow_mode = shadow_mode

    @staticmethod
    def compute_preference_hash(preferences: dict[str, Any] | None) -> str:
        """Computes SHA-256 fingerprint of normalized user preferences."""
        if not preferences:
            return "0" * 64
        serialized = json.dumps(
            preferences, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    @staticmethod
    def detect_active_travel_advisories(
        query_text: str,
        evidence_by_domain: dict[str, Any] | None = None,
    ) -> bool:
        """Inspects query text and provider evidence for active travel advisories or safety alerts."""
        advisory_keywords = {
            "advisory",
            "warning",
            "level 3",
            "level 4",
            "do not travel",
            "reconsider travel",
            "visa required",
            "entry restriction",
            "curfew",
            "storm warning",
            "unrest",
            "state department warning",
            "severe weather",
            "high severity",
            "evacuation order",
            "emergency alert",
            "active advisory",
        }
        text_to_check = query_text.lower()
        if evidence_by_domain:
            for val in evidence_by_domain.values():
                if isinstance(val, str):
                    text_to_check += " " + val.lower()
                elif isinstance(val, dict):
                    text_to_check += " " + json.dumps(val).lower()
        return any(kw in text_to_check for kw in advisory_keywords)

    @staticmethod
    def detect_corporate_discount(
        query_text: str,
        preferences: dict[str, Any] | None = None,
        tenant_policy: dict[str, Any] | None = None,
    ) -> bool:
        """Conservatively bypass caching for requests involving negotiated discounts or codes."""
        discount_keys = {
            "corporate_discount",
            "corporate_discounts",
            "discount_code",
            "promo_code",
            "coupon_code",
            "negotiated_rate",
        }
        for context in (preferences or {}, tenant_policy or {}):
            for key, value in context.items():
                if str(key).casefold() in discount_keys and bool(value):
                    return True
        text = query_text.casefold()
        return any(
            phrase in text
            for phrase in ("corporate discount", "promo code", "discount code", "coupon code")
        )

    def build_cache_key(
        self,
        tenant_id: str,
        user_id: str,
        raw_query: str,
        preferences: dict[str, Any] | None = None,
        prompt_version_id: str = "v2.4",
    ) -> SemanticCacheKey:
        """Constructs scrubbed, tenant-isolated semantic cache key."""
        if not tenant_id.strip() or not user_id.strip() or not prompt_version_id.strip():
            raise ValueError("Tenant, user, and prompt version identifiers are required")
        clean_query = redact_pii(raw_query).strip().lower()
        if not clean_query:
            raise ValueError("Semantic cache query cannot be empty after PII redaction")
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
        cache_control_no_cache: bool = False,
    ) -> CachedItineraryPayload | None:
        """Return a cache hit only when serving is enabled; disabled shadow mode is candidate-only."""
        return await self._lookup_candidate(
            cache_key,
            security_tier=security_tier,
            has_corporate_discount=has_corporate_discount,
            active_travel_advisories=active_travel_advisories,
            force_live=force_live,
            cache_control_no_cache=cache_control_no_cache,
            allow_shadow_candidate=False,
        )

    async def lookup_shadow_candidate(
        self,
        cache_key: SemanticCacheKey,
        security_tier: str = "STANDARD",
        has_corporate_discount: bool = False,
        active_travel_advisories: bool = False,
        force_live: bool = False,
        cache_control_no_cache: bool = False,
    ) -> CachedItineraryPayload | None:
        """Return a candidate for evaluation only; shadow candidates are never serving hits."""
        if not self.shadow_mode or self.enabled:
            return None
        return await self._lookup_candidate(
            cache_key,
            security_tier=security_tier,
            has_corporate_discount=has_corporate_discount,
            active_travel_advisories=active_travel_advisories,
            force_live=force_live,
            cache_control_no_cache=cache_control_no_cache,
            allow_shadow_candidate=True,
        )

    async def _lookup_candidate(
        self,
        cache_key: SemanticCacheKey,
        security_tier: str = "STANDARD",
        has_corporate_discount: bool = False,
        active_travel_advisories: bool = False,
        force_live: bool = False,
        cache_control_no_cache: bool = False,
        allow_shadow_candidate: bool = False,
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
            cache_control_no_cache=cache_control_no_cache,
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

        # Embedding infrastructure is optional for live synthesis: failures become cache misses.
        try:
            query_vector = await self.embedding_provider.generate_embedding(cache_key.query_text)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            logger.warning("Semantic cache embedding lookup unavailable: %s", exc)
            return None

        # Gate 2: Multi-Tenant & User-Scoped Vector Search
        search_filter = cache_key.to_lookup_filter()
        try:
            results = await self.vector_store.search(
                vector=query_vector,
                filter_metadata=search_filter,
                top_k=1,
                min_score=self.similarity_threshold,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Semantic cache vector lookup unavailable: %s", exc)
            return None

        if not results:
            return None

        match = results[0]
        payload_data = match.metadata.get("payload")
        if not isinstance(payload_data, dict):
            logger.warning("Ignoring malformed semantic cache payload %s", match.cache_id)
            return None

        try:
            cached_payload = CachedItineraryPayload(**payload_data)
        except (TypeError, ValueError):
            logger.warning("Ignoring incompatible semantic cache payload %s", match.cache_id)
            return None

        if (
            cached_payload.tenant_id != cache_key.tenant_id
            or cached_payload.user_id != cache_key.user_id
        ):
            logger.error("Semantic cache payload scope mismatch for cache entry %s", match.cache_id)
            return None

        cached_payload.cosine_similarity_score = match.score
        cached_payload.cache_entry_id = match.cache_id

        # Gate 3: Composite TTL Freshness Verification
        if not cached_payload.is_fresh():
            logger.info(
                "Semantic cache match expired for tenant %s. Invalidating.",
                cache_key.tenant_id,
            )
            await self.vector_store.delete_by_filter(
                {"tenant_id": cache_key.tenant_id, "cache_id": match.cache_id}
            )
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
            "Semantic cache HIT (Score: %.4f, Shadow: %s, Serving: %s) for tenant %s",
            match.score,
            self.shadow_mode,
            self.enabled,
            cache_key.tenant_id,
        )
        # Shadow mode may measure candidate hits but must never serve cached output.
        if not self.enabled and not allow_shadow_candidate:
            return None

        return cached_payload

    def evaluate_shadow_telemetry(
        self,
        cached_payload: CachedItineraryPayload,
        live_synthesized_text: str,
        live_claims: Sequence[dict[str, Any] | Any] | None = None,
        live_latency_ms: float = 0.0,
        live_cost_usd: float = 0.0,
        adjudicated_correct: bool | None = None,
        unsupported_claim_delta_pct: float | None = None,
        p99_latency_ms: float | None = None,
        token_savings_pct: float | None = None,
    ) -> ShadowTelemetryRecord:
        """Evaluates shadow lookup against live synthesis output for telemetry and 14-day benchmark."""
        cached_claim_texts = {
            c.get("text", "").strip().lower()
            if isinstance(c, dict)
            else getattr(c, "text", "").strip().lower()
            for c in (cached_payload.claims or [])
        }
        live_claim_texts = {
            c.get("text", "").strip().lower()
            if isinstance(c, dict)
            else getattr(c, "text", "").strip().lower()
            for c in (live_claims or [])
        }
        if cached_claim_texts and live_claim_texts:
            intersection = cached_claim_texts.intersection(live_claim_texts)
            union = cached_claim_texts.union(live_claim_texts)
            claim_parity = len(intersection) / len(union) if union else 1.0
        elif not cached_claim_texts and not live_claim_texts:
            claim_parity = 1.0
        else:
            claim_parity = 0.0

        words_cached = set(cached_payload.synthesized_text.lower().split())
        words_live = set(live_synthesized_text.lower().split())
        if words_cached and words_live:
            text_sim = len(words_cached.intersection(words_live)) / len(
                words_cached.union(words_live)
            )
        else:
            text_sim = 1.0 if words_cached == words_live else 0.0

        pass_benchmark = (
            cached_payload.cosine_similarity_score >= self.similarity_threshold
            and claim_parity >= 0.80
        )
        record = ShadowTelemetryRecord(
            cache_id=cached_payload.cache_entry_id or cached_payload.itinerary_id,
            tenant_id=cached_payload.tenant_id,
            user_id=cached_payload.user_id,
            query_text=cached_payload.query_text,
            cosine_similarity_score=cached_payload.cosine_similarity_score,
            claim_parity_score=claim_parity,
            text_similarity_score=text_sim,
            latency_saved_ms=max(0.0, live_latency_ms),
            token_cost_saved_usd=max(0.0, live_cost_usd),
            timestamp_iso=datetime.now(UTC).isoformat(),
            pass_14day_benchmark=pass_benchmark,
            adjudicated_correct=adjudicated_correct,
            unsupported_claim_delta_pct=unsupported_claim_delta_pct,
            p99_latency_ms=p99_latency_ms,
            token_savings_pct=token_savings_pct,
        )
        logger.info(
            "Semantic cache shadow telemetry evaluated for tenant %s [CacheID: %s]: "
            "ClaimParity=%.2f, TextSim=%.2f, LatencySaved=%.1fms, PassBenchmark=%s",
            cached_payload.tenant_id,
            cached_payload.itinerary_id,
            claim_parity,
            text_sim,
            live_latency_ms,
            pass_benchmark,
        )
        return record

    async def persist_shadow_telemetry(self, record: ShadowTelemetryRecord) -> None:
        """Persist a shadow evaluation without storing raw query text."""
        from services.common.db_repositories.semantic_cache import (
            db_record_semantic_cache_shadow_telemetry,
        )

        try:
            await db_record_semantic_cache_shadow_telemetry(asdict(record))
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            logger.warning("Unable to persist semantic cache shadow telemetry: %s", exc)

    def calculate_composite_ttl(
        self,
        evidence_records: Sequence[EvidenceRecord | dict[str, Any]],
        now: datetime | None = None,
    ) -> int:
        """Calculate the strict minimum remaining TTL across itinerary evidence."""
        ref_time = now or datetime.now(UTC)
        if ref_time.tzinfo is None:
            ref_time = ref_time.replace(tzinfo=UTC)

        min_remaining_seconds = float(DomainTTL.DEFAULT)
        for rec in evidence_records:
            if isinstance(rec, EvidenceRecord):
                domain = rec.domain
                fetched_at = rec.fetched_at
                invalid_timestamp = fetched_at is None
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
                invalid_timestamp = fetched_at is None

            d_ttl = CacheKeyManager.get_default_ttl(domain)
            if invalid_timestamp:
                remaining = 0.0
            elif fetched_at:
                if fetched_at.tzinfo is None:
                    fetched_at = fetched_at.replace(tzinfo=UTC)
                if fetched_at > ref_time.replace(microsecond=0) + timedelta(minutes=5):
                    remaining = 0.0
                else:
                    elapsed = max(0.0, (ref_time - fetched_at).total_seconds())
                    remaining = max(0.0, float(d_ttl) - elapsed)
            else:
                remaining = float(d_ttl)

            explicit_expiry = (
                rec.expires_at if isinstance(rec, EvidenceRecord) else rec.get("expires_at")
            )
            if isinstance(explicit_expiry, str) and explicit_expiry:
                try:
                    explicit_expiry = datetime.fromisoformat(explicit_expiry)
                except ValueError:
                    explicit_expiry = ref_time
            if isinstance(explicit_expiry, datetime):
                if explicit_expiry.tzinfo is None:
                    explicit_expiry = explicit_expiry.replace(tzinfo=UTC)
                remaining = min(remaining, max(0.0, (explicit_expiry - ref_time).total_seconds()))

            min_remaining_seconds = min(min_remaining_seconds, remaining)

        return max(0, int(min_remaining_seconds))

    async def store(
        self,
        cache_key: SemanticCacheKey,
        synthesized_text: str,
        claims: Sequence[Claim | dict[str, Any]],
        evidence_records: Sequence[EvidenceRecord | dict[str, Any]],
        warnings: list[str] | None = None,
    ) -> bool:
        """Stores validated itinerary payload in vector index with strict composite TTL decay."""
        if not self.enabled and not self.shadow_mode:
            return False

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

        if not evidence_records:
            logger.info("Skipping semantic cache write because no source evidence was supplied")
            return False

        for evidence in evidence_records:
            status = (
                evidence.provider_status
                if isinstance(evidence, EvidenceRecord)
                else evidence.get("provider_status") or evidence.get("status")
            )
            if str(status or "").strip().casefold() not in {"available", "live", "cached"}:
                logger.info(
                    "Skipping semantic cache write because evidence status is not cacheable"
                )
                return False

        now = datetime.now(UTC)
        min_ttl_seconds = self.calculate_composite_ttl(evidence_records, now=now)
        if min_ttl_seconds <= 0:
            logger.info("Skipping semantic cache write because evidence is already stale")
            return False

        expires_at_dt = datetime.fromtimestamp(now.timestamp() + min_ttl_seconds, UTC)
        claims_serialized = [asdict(c) if isinstance(c, Claim) else c for c in claims]
        evidence_serialized = [
            asdict(e) if isinstance(e, EvidenceRecord) else e for e in evidence_records
        ]
        cache_id = f"cache_{uuid.uuid4().hex}"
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

        try:
            query_vector = await self.embedding_provider.generate_embedding(cache_key.query_text)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            logger.warning("Semantic cache embedding write unavailable: %s", exc)
            return False

        try:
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
        except Exception as exc:  # noqa: BLE001
            logger.warning("Semantic cache vector write unavailable: %s", exc)
            return False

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

    async def invalidate_prompt_version(self, tenant_id: str, prompt_version_id: str) -> int:
        """Purges outdated prompt entries within one tenant security boundary."""
        count = await self.vector_store.delete_by_filter(
            {"tenant_id": tenant_id, "prompt_version_id": prompt_version_id}
        )
        logger.info(
            "Invalidated %d semantic cache entries for prompt version %s",
            count,
            prompt_version_id,
        )
        return count

    async def invalidate_superseded_prompt_versions(
        self, tenant_id: str, active_prompt_version_id: str
    ) -> int:
        """Purges all prompt entries for a tenant that do not match the active prompt version."""
        count = await self.vector_store.delete_superseded_prompt_versions(
            tenant_id=tenant_id, active_prompt_version_id=active_prompt_version_id
        )
        logger.info(
            "Invalidated %d superseded semantic cache entries for tenant %s (active: %s)",
            count,
            tenant_id,
            active_prompt_version_id,
        )
        return count


def create_semantic_cache_manager(
    vector_provider: str | None = None,
    embedding_model: str | None = None,
    similarity_threshold: float | None = None,
    enabled: bool | None = None,
    shadow_mode: bool | None = None,
    db_pool: Any = None,
) -> SemanticCacheManager:
    """Factory function wiring configured vector provider, embedding provider, and feature flags."""
    try:
        from services.core.config.feature_flags import FeatureFlagSettings

        ff_settings = FeatureFlagSettings.load()
    except Exception:  # noqa: BLE001
        ff_settings = None

    v_provider = (
        vector_provider
        or (getattr(ff_settings, "semantic_cache_vector_provider", None) if ff_settings else None)
        or "pgvector"
    )
    e_model = (
        embedding_model
        or (getattr(ff_settings, "semantic_cache_embedding_model", None) if ff_settings else None)
        or "gemini-embedding-001"
    )
    threshold = (
        similarity_threshold
        if similarity_threshold is not None
        else (
            getattr(ff_settings, "semantic_cache_similarity_threshold", 0.95)
            if ff_settings
            else 0.95
        )
    )
    is_enabled = (
        enabled
        if enabled is not None
        else (getattr(ff_settings, "enable_semantic_cache", False) if ff_settings else False)
    )
    is_shadow = (
        shadow_mode
        if shadow_mode is not None
        else (getattr(ff_settings, "semantic_cache_shadow_mode", True) if ff_settings else True)
    )

    provider_name = v_provider.strip().lower()
    if provider_name == "pgvector":
        store: VectorStoreAdapter = PgvectorStoreAdapter(db_pool=db_pool)
    elif provider_name in {"in_memory", "memory"}:
        store = InMemoryVectorStoreAdapter()
    else:
        raise ValueError(f"Unsupported semantic cache vector provider: {v_provider}")

    emb_provider: EmbeddingProvider = ProductionEmbeddingProvider(model_name=e_model)
    return SemanticCacheManager(
        vector_store=store,
        embedding_provider=emb_provider,
        similarity_threshold=threshold,
        enabled=is_enabled,
        shadow_mode=is_shadow,
    )
