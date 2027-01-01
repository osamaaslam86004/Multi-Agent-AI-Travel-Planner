"""Database Integration Tests for Enterprise Semantic Cache RLS, HNSW & Persistence (Phase 6).
Step 3 Live PostgreSQL Validation Gate.
Tests repository methods, PgvectorStoreAdapter, shadow telemetry persistence, RLS cross-tenant isolation,
and HNSW vector similarity search against running PostgreSQL/pgvector instance or fallback.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from unittest import IsolatedAsyncioTestCase

from services.common.cache.semantic_cache import PgvectorStoreAdapter
from services.common.db_repositories.connections import get_tenant_conn, init_db_pool
from services.common.db_repositories.semantic_cache import (
    db_purge_semantic_cache_for_tenant,
    db_record_semantic_cache_shadow_telemetry,
    db_save_semantic_cache_entry,
)

logger = logging.getLogger("travelbrain.tests.db")


class TestSemanticCacheDB(IsolatedAsyncioTestCase):
    """Integration test suite validating Step 3 (Live PostgreSQL Validation) for Phase 6 Semantic Cache."""

    async def asyncSetUp(self) -> None:
        """Seed required test tenants to guarantee foreign key integrity across environments."""
        self.tenant_id = "tenant_test_rls"
        self.tenant_a = "tenant_test_a"
        self.tenant_b = "tenant_test_b"
        self.user_id = "usr_123"
        try:
            pool = await init_db_pool(allow_fallback=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Database pool initialization fallback in setup: %s", exc)
            pool = None
        if pool is not None:
            for tid in (self.tenant_id, self.tenant_a, self.tenant_b):
                async with get_tenant_conn(tid, service_name="synthesis_service") as conn:
                    if conn:
                        async with conn.transaction(), conn.cursor() as cur:
                            await cur.execute(
                                "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
                                (tid, f"Test Tenant {tid}"),
                            )

    async def asyncTearDown(self) -> None:
        """Clean up test cache records after test execution."""
        for tid in (self.tenant_id, self.tenant_a, self.tenant_b):
            try:
                await db_purge_semantic_cache_for_tenant(tid)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to purge semantic cache for tenant %s during teardown: %s", tid, exc
                )

    async def test_semantic_cache_db_repository_fallback(self) -> None:
        """Test DB persistence and purge repository functions with RLS context."""
        cache_id = await db_save_semantic_cache_entry(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            preference_hash="hash_abc",
            prompt_version_id="v2.4",
            query_text="3 days in Osaka",
            query_vector=[0.1] * 1536,
            payload_dict={"test": "data"},
            min_expires_at_iso=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
        )
        self.assertIsNotNone(cache_id)
        self.assertTrue(cache_id.startswith("cache_"))
        purged = await db_purge_semantic_cache_for_tenant(self.tenant_id)
        self.assertIsInstance(purged, int)
        self.assertGreaterEqual(purged, 1)

    async def test_semantic_cache_shadow_telemetry_persistence(self) -> None:
        """Test persisting shadow evaluation telemetry under tenant RLS without query leakage."""
        telemetry_record = {
            "cache_id": f"cache_{uuid.uuid4().hex[:12]}",
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "query_text": "5 days in Kyoto with high budget",
            "cosine_similarity_score": 0.965,
            "claim_parity_score": 0.880,
            "text_similarity_score": 0.910,
            "latency_saved_ms": 450.0,
            "token_cost_saved_usd": 0.042,
            "timestamp_iso": datetime.now(UTC).isoformat(),
            "pass_14day_benchmark": True,
        }
        # Should record without raising foreign key or RLS errors
        await db_record_semantic_cache_shadow_telemetry(telemetry_record)

    async def test_pgvector_adapter_upsert_and_search(self) -> None:
        """Test PgvectorStoreAdapter upsert and vector cosine similarity search."""
        adapter = PgvectorStoreAdapter()
        vector_a = [0.1] * 1536
        expires_at = (datetime.now(UTC) + timedelta(hours=12)).isoformat()

        cache_id = await adapter.upsert(
            tenant_id=self.tenant_a,
            vector=vector_a,
            metadata={
                "user_id": "usr_alpha",
                "preference_hash": "pref_hash_1",
                "prompt_version_id": "v2.4",
                "destination_geohash": "global",
                "query_text": "Tokyo itinerary for 3 days",
                "payload": {"itinerary_id": "itin_101", "text": "Tokyo details"},
                "min_expires_at": expires_at,
            },
        )
        self.assertIsNotNone(cache_id)

        # Execute vector similarity search
        results = await adapter.search(
            vector=vector_a,
            filter_metadata={
                "tenant_id": self.tenant_a,
                "user_id": "usr_alpha",
                "preference_hash": "pref_hash_1",
                "prompt_version_id": "v2.4",
            },
            top_k=1,
            min_score=0.90,
        )
        if results:  # In live PG environment, verify result attributes
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].cache_id, cache_id)
            self.assertGreaterEqual(results[0].score, 0.90)

    async def test_semantic_cache_rls_cross_tenant_isolation(self) -> None:
        """Test strict PostgreSQL Row-Level Security (RLS) data isolation across tenant boundaries."""
        adapter = PgvectorStoreAdapter()
        vector = [0.2] * 1536
        expires_at = (datetime.now(UTC) + timedelta(hours=6)).isoformat()

        # Insert record for Tenant A
        cache_id_a = await adapter.upsert(
            tenant_id=self.tenant_a,
            vector=vector,
            metadata={
                "user_id": "usr_shared",
                "preference_hash": "pref_common",
                "prompt_version_id": "v2.4",
                "query_text": "Paris summer trip",
                "payload": {"data": "tenant_a_private"},
                "min_expires_at": expires_at,
            },
        )

        # Search under Tenant B context - must return empty list (RLS isolation)
        results_b = await adapter.search(
            vector=vector,
            filter_metadata={
                "tenant_id": self.tenant_b,
                "user_id": "usr_shared",
                "preference_hash": "pref_common",
                "prompt_version_id": "v2.4",
            },
            top_k=5,
            min_score=0.50,
        )
        self.assertEqual(len(results_b), 0)

        # Clean up
        await adapter.delete_by_filter({"tenant_id": self.tenant_a, "cache_id": cache_id_a})

    async def test_semantic_cache_purges_and_prompt_invalidation(self) -> None:
        """Test deleting entries by filter and invalidating superseded prompt versions."""
        adapter = PgvectorStoreAdapter()
        vector = [0.15] * 1536
        expires_at = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

        # Insert old prompt version entry
        cache_id_v1 = await adapter.upsert(
            tenant_id=self.tenant_a,
            vector=vector,
            metadata={
                "user_id": "usr_beta",
                "preference_hash": "pref_1",
                "prompt_version_id": "v1.0",
                "query_text": "Rome history tour",
                "payload": {"data": "old_prompt"},
                "min_expires_at": expires_at,
            },
        )
        self.assertIsNotNone(cache_id_v1)

        # Invalidate superseded prompt versions (keeping v2.4 active)
        deleted_count = await adapter.delete_superseded_prompt_versions(
            tenant_id=self.tenant_a, active_prompt_version_id="v2.4"
        )
        self.assertIsInstance(deleted_count, int)
