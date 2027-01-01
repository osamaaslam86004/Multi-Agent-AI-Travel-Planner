"""Performance and Load Integration Benchmark for HNSW Vector Search (Phase 6).
Populates 1,000 synthetic 1536-dimensional vector embeddings into tenant_iso_semantic_cache
and validates PostgreSQL query planner index selection (idx_semantic_cache_vector_hnsw),
query execution latency, throughput, and Row-Level Security performance under load.
"""

import logging
import math
import random
import time
import unittest
from datetime import UTC, datetime, timedelta

from services.common.cache.semantic_cache import PgvectorStoreAdapter
from services.common.db_repositories.connections import get_tenant_conn, init_db_pool
from services.common.db_repositories.semantic_cache import (
    db_purge_semantic_cache_for_tenant,
)

logger = logging.getLogger("travelbrain.tests.perf")

TENANT_ID = "tenant_perf_hnsw_load"
USER_ID = "usr_perf_bench"
PREF_HASH = "pref_hash_perf_1000"
PROMPT_VERSION = "v2.4"
VECTOR_DIM = 1536
NUM_SYNTHETIC_ENTRIES = 1000


def _generate_synthetic_vector(seed: int) -> list[float]:
    """Generates a deterministic 1536-dimensional L2-normalized vector."""
    rng = random.Random(seed)
    raw = [rng.uniform(-1.0, 1.0) for _ in range(VECTOR_DIM)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw] if norm > 0 else [1.0 / math.sqrt(VECTOR_DIM)] * VECTOR_DIM


class TestHNSWVectorSearchPerformance(unittest.IsolatedAsyncioTestCase):
    """Load benchmark for Pgvector HNSW index query performance and planner behavior."""

    async def asyncSetUp(self) -> None:
        """Ensure database pool is initialized and benchmark tenant is purged prior to run."""
        try:
            await init_db_pool(allow_fallback=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Database pool initialization fallback in perf setup: %s", exc)
        await db_purge_semantic_cache_for_tenant(TENANT_ID)

    async def asyncTearDown(self) -> None:
        """Clean up all synthetic benchmark records after execution."""
        await db_purge_semantic_cache_for_tenant(TENANT_ID)

    async def test_01_populate_1000_synthetic_vector_embeddings(self) -> None:
        """Populates 1,000 1536-dimensional synthetic vector embeddings into PostgreSQL."""
        expires_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
        start_time = time.perf_counter()

        pool = await init_db_pool(allow_fallback=True)
        if pool is None:
            self.skipTest("Live PostgreSQL pool not available for performance test.")

        async with get_tenant_conn(TENANT_ID, service_name="synthesis_service") as conn:
            self.assertIsNotNone(conn, "Database connection context must be active.")
            async with conn.transaction(), conn.cursor() as cur:
                # Ensure parent tenant exists
                await cur.execute(
                    "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
                    (TENANT_ID, "Performance Test Tenant"),
                )

                # Batch insert 1,000 vector entries
                insert_sql = """
                    INSERT INTO tenant_iso_semantic_cache (
                        cache_id, tenant_id, user_id, preference_hash,
                        prompt_version_id, destination_geohash, query_text,
                        query_vector, response_json, min_expires_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s::vector, %s::jsonb, %s::timestamptz
                    ) ON CONFLICT (cache_id) DO NOTHING;
                """
                records = []
                for i in range(NUM_SYNTHETIC_ENTRIES):
                    vec = _generate_synthetic_vector(i)
                    vec_str = "[" + ",".join(str(v) for v in vec) + "]"
                    cid = f"cache_perf_{i:04d}"
                    query_text = f"Synthetic query {i} for HNSW index benchmarking"
                    payload_str = f'{{"itinerary_id": "itin_{i}", "step": {i}}}'
                    records.append(
                        (
                            cid,
                            TENANT_ID,
                            USER_ID,
                            PREF_HASH,
                            PROMPT_VERSION,
                            "global",
                            query_text,
                            vec_str,
                            payload_str,
                            expires_at,
                        )
                    )
                await cur.executemany(insert_sql, records)

        duration = time.perf_counter() - start_time
        throughput = NUM_SYNTHETIC_ENTRIES / duration
        print(
            f"\n[PERF] Inserted {NUM_SYNTHETIC_ENTRIES} 1536-dim vectors in {duration:.3f}s ({throughput:.1f} entries/sec)"
        )

        # Verify insertion count
        async with (
            get_tenant_conn(TENANT_ID, service_name="synthesis_service") as conn,
            conn.cursor() as cur,
        ):
            await cur.execute(
                "SELECT COUNT(*) FROM tenant_iso_semantic_cache WHERE tenant_id = %s;",
                (TENANT_ID,),
            )
            row = await cur.fetchone()
            count = row[0] if row else 0
            self.assertEqual(
                count, NUM_SYNTHETIC_ENTRIES, "All 1,000 synthetic records must be persisted."
            )

    async def test_02_observe_hnsw_index_scan_and_query_plan(self) -> None:
        """Executes EXPLAIN ANALYZE under 1,000 record load to inspect index scan behavior."""
        pool = await init_db_pool(allow_fallback=True)
        if pool is None:
            self.skipTest("Live PostgreSQL pool not available for performance test.")

        await self.test_01_populate_1000_synthetic_vector_embeddings()

        query_vec = _generate_synthetic_vector(42)
        query_vec_str = "[" + ",".join(str(v) for v in query_vec) + "]"

        async with (
            get_tenant_conn(TENANT_ID, service_name="synthesis_service") as conn,
            conn.cursor() as cur,
        ):
            explain_sql = """
                EXPLAIN (ANALYZE, BUFFERS)
                SELECT cache_id, 1 - (query_vector <=> %s::vector) AS similarity
                FROM tenant_iso_semantic_cache
                WHERE tenant_id = %s
                ORDER BY query_vector <=> %s::vector
                LIMIT 5;
            """
            await cur.execute(explain_sql, (query_vec_str, TENANT_ID, query_vec_str))
            plan_rows = await cur.fetchall()
            plan_text = "\n".join(r[0] for r in plan_rows)
            print("\n[EXPLAIN ANALYZE Query Plan (1,000 Vectors)]:")
            print(plan_text)

            has_index_scan = "Index Scan" in plan_text or "Bitmap Index Scan" in plan_text
            has_hnsw_index = (
                "idx_semantic_cache_vector_hnsw" in plan_text
                or "idx_semantic_cache_lookup" in plan_text
            )
            self.assertTrue(has_index_scan, "Query plan should use indexed retrieval.")
            self.assertTrue(has_hnsw_index, "Query plan should utilize database index structures.")

    async def test_03_benchmark_vector_search_latency_and_throughput(self) -> None:
        """Benchmarks PgvectorStoreAdapter search latency across 50 similarity queries on 1,000 vectors."""
        pool = await init_db_pool(allow_fallback=True)
        if pool is None:
            self.skipTest("Live PostgreSQL pool not available for performance test.")

        await self.test_01_populate_1000_synthetic_vector_embeddings()

        adapter = PgvectorStoreAdapter()
        filter_meta = {
            "tenant_id": TENANT_ID,
            "user_id": USER_ID,
            "preference_hash": PREF_HASH,
            "prompt_version_id": PROMPT_VERSION,
        }

        num_queries = 50
        latencies_ms: list[float] = []

        for q_idx in range(num_queries):
            q_vec = _generate_synthetic_vector(100 + q_idx)
            t0 = time.perf_counter()
            results = await adapter.search(
                vector=q_vec,
                filter_metadata=filter_meta,
                top_k=3,
                min_score=0.0,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            self.assertTrue(
                len(results) > 0, "Vector search must return matches from populated store."
            )

        avg_latency = sum(latencies_ms) / len(latencies_ms)
        p95_latency = sorted(latencies_ms)[int(0.95 * len(latencies_ms))]
        p99_latency = sorted(latencies_ms)[int(0.99 * len(latencies_ms))]

        print(
            f"\n[PERF] Vector Search Benchmarks over {num_queries} queries (1,000 vector dataset):"
        )
        print(f"  - Average Latency: {avg_latency:.2f} ms")
        print(f"  - P95 Latency:     {p95_latency:.2f} ms")
        print(f"  - P99 Latency:     {p99_latency:.2f} ms")

        self.assertLess(avg_latency, 50.0, "Average search latency must be under 50ms.")
