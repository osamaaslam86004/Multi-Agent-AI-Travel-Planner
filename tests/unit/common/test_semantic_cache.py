"""Unit Tests for Enterprise Semantic Cache & 4-Gate Governance Architecture (Phase 6)."""

from datetime import UTC, datetime, timedelta
from unittest import IsolatedAsyncioTestCase

from services.common.ai_trust.claims import Claim, ClaimStatus, EvidenceRecord
from services.common.cache.semantic_cache import (
    InMemoryVectorStoreAdapter,
    LocalEmbeddingProvider,
    SemanticCacheManager,
)


class TestSemanticCacheUnit(IsolatedAsyncioTestCase):
    async def test_gate_1_security_threat_model_bypasses(self) -> None:
        mgr = SemanticCacheManager(enabled=True)

        # Test STRICT security tier bypass
        bypassed, reason = mgr.evaluate_gate_1_security_bypass("tenant_1", security_tier="STRICT")
        self.assertTrue(bypassed)
        self.assertIn("SECURITY_TIER_BYPASS", reason)

        # Test HIGH_COMPLIANCE security tier bypass
        bypassed, _ = mgr.evaluate_gate_1_security_bypass(
            "tenant_1", security_tier="HIGH_COMPLIANCE"
        )
        self.assertTrue(bypassed)

        # Test corporate discount bypass
        bypassed, reason = mgr.evaluate_gate_1_security_bypass(
            "tenant_1", security_tier="STANDARD", has_corporate_discount=True
        )
        self.assertTrue(bypassed)
        self.assertEqual(reason, "CORPORATE_DISCOUNT_REALTIME_REQUIRED")

        # Test safety advisory bypass
        bypassed, reason = mgr.evaluate_gate_1_security_bypass(
            "tenant_1", security_tier="STANDARD", active_travel_advisories=True
        )
        self.assertTrue(bypassed)
        self.assertEqual(reason, "SAFETY_ADVISORY_REALTIME_REQUIRED")

        # Test cleared check
        bypassed, reason = mgr.evaluate_gate_1_security_bypass("tenant_1", security_tier="STANDARD")
        self.assertFalse(bypassed)
        self.assertEqual(reason, "CLEARED")

    async def test_pillar_2_multi_tenant_and_user_isolation(self) -> None:
        embedder = LocalEmbeddingProvider()
        vstore = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=vstore, embedding_provider=embedder, enabled=True)

        key_tenant_a = mgr.build_cache_key(
            tenant_id="tenant_a",
            user_id="user_1",
            raw_query="Plan 3 days in Tokyo",
            preferences={"budget": "mid"},
        )
        key_tenant_b = mgr.build_cache_key(
            tenant_id="tenant_b",
            user_id="user_1",
            raw_query="Plan 3 days in Tokyo",
            preferences={"budget": "mid"},
        )

        claims = [
            Claim(
                claim_id="c1",
                text="Flight to NRT",
                domain="flight",
                status=ClaimStatus.VERIFIED_SOURCE_FACT,
            )
        ]
        evidence = [
            EvidenceRecord(
                evidence_id="e1",
                domain="flight",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]

        # Store under Tenant A
        stored = await mgr.store(key_tenant_a, "Tenant A Itinerary", claims, evidence)
        self.assertTrue(stored)

        # Lookup with Tenant A -> Match
        res_a = await mgr.lookup(key_tenant_a)
        self.assertIsNotNone(res_a)
        if res_a:
            self.assertEqual(res_a.synthesized_text, "Tenant A Itinerary")

        # Lookup with Tenant B -> No match (Strict Tenant Isolation)
        res_b = await mgr.lookup(key_tenant_b)
        self.assertIsNone(res_b)

    async def test_pillar_2_user_preference_fingerprint_isolation(self) -> None:
        embedder = LocalEmbeddingProvider()
        vstore = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=vstore, embedding_provider=embedder, enabled=True)

        # User A (Veg) vs User B (Keto) same query
        key_user_a = mgr.build_cache_key(
            tenant_id="tenant_1",
            user_id="user_a",
            raw_query="Trip to Paris",
            preferences={"diet": "vegetarian"},
        )
        key_user_b = mgr.build_cache_key(
            tenant_id="tenant_1",
            user_id="user_b",
            raw_query="Trip to Paris",
            preferences={"diet": "keto"},
        )

        claims = [
            Claim(
                claim_id="c1",
                text="Veg restaurant in Paris",
                domain="activities",
                status=ClaimStatus.VERIFIED_SOURCE_FACT,
            )
        ]
        evidence = [
            EvidenceRecord(
                evidence_id="e1",
                domain="activities",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]

        await mgr.store(key_user_a, "Veg Paris Trip", claims, evidence)

        # User A retrieves cached response
        hit_a = await mgr.lookup(key_user_a)
        self.assertIsNotNone(hit_a)
        if hit_a:
            self.assertEqual(hit_a.synthesized_text, "Veg Paris Trip")

        # User B does NOT retrieve User A's response
        hit_b = await mgr.lookup(key_user_b)
        self.assertIsNone(hit_b)

    async def test_pillar_3_composite_ttl_decay_and_freshness(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        now = datetime.now(UTC)

        # Flight fetched 20h ago (TTL 24h -> 4h remaining = 14400s)
        flight_ev = EvidenceRecord(
            evidence_id="f1",
            domain="flight",
            provider_status="AVAILABLE",
            fetched_at=now - timedelta(hours=20),
        )
        # Weather fetched 5h ago (TTL 6h -> 1h remaining = 3600s)
        weather_ev = EvidenceRecord(
            evidence_id="w1",
            domain="weather",
            provider_status="AVAILABLE",
            fetched_at=now - timedelta(hours=5),
        )

        ttl = mgr.calculate_composite_ttl([flight_ev, weather_ev], now=now)
        self.assertLessEqual(ttl, 3600)  # Strictly bounded by shortest remaining TTL (weather)

    async def test_pillar_3_unsupported_claim_rejection(self) -> None:
        embedder = LocalEmbeddingProvider()
        vstore = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=vstore, embedding_provider=embedder, enabled=True)

        key = mgr.build_cache_key("t1", "u1", "Query with unsupported claim")
        bad_claims = [
            Claim(
                claim_id="c1",
                text="Fake free flight",
                domain="flight",
                status=ClaimStatus.UNSUPPORTED,
            )
        ]
        evidence = [
            EvidenceRecord(evidence_id="e1", domain="flight", provider_status="UNAVAILABLE")
        ]

        # Refuses to store payload containing UNSUPPORTED claim
        stored = await mgr.store(key, "Bad Itinerary", bad_claims, evidence)
        self.assertFalse(stored)

    async def test_invalidation_workflows(self) -> None:
        embedder = LocalEmbeddingProvider()
        vstore = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=vstore, embedding_provider=embedder, enabled=True)

        key1 = mgr.build_cache_key("tenant_x", "user_1", "Tokyo trip")
        key2 = mgr.build_cache_key("tenant_x", "user_2", "Kyoto trip")

        claims = [
            Claim(
                claim_id="c1",
                text="Fact",
                domain="destination",
                status=ClaimStatus.VERIFIED_SOURCE_FACT,
            )
        ]
        evidence = [
            EvidenceRecord(
                evidence_id="e1",
                domain="destination",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]

        await mgr.store(key1, "Itinerary 1", claims, evidence)
        await mgr.store(key2, "Itinerary 2", claims, evidence)

        self.assertIsNotNone(await mgr.lookup(key1))
        self.assertIsNotNone(await mgr.lookup(key2))

        # Invalidate user 1
        inv_count = await mgr.invalidate_user("tenant_x", "user_1")
        self.assertGreaterEqual(inv_count, 1)

        self.assertIsNone(await mgr.lookup(key1))
        self.assertIsNotNone(await mgr.lookup(key2))

        # Invalidate whole tenant
        inv_tenant = await mgr.invalidate_tenant("tenant_x")
        self.assertGreaterEqual(inv_tenant, 1)
        self.assertIsNone(await mgr.lookup(key2))
