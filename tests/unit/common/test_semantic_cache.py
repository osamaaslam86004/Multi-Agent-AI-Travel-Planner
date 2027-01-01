"""Unit Tests for Enterprise Semantic Cache & 4-Gate Governance Architecture (Phase 6)."""

from datetime import UTC, datetime, timedelta
from unittest import IsolatedAsyncioTestCase

import httpx

from services.common.ai_trust.claims import Claim, ClaimStatus, EvidenceRecord
from services.common.cache.invalidation_consumer import (
    SemanticCacheInvalidationConsumer,
)
from services.common.cache.semantic_cache import (
    CachedItineraryPayload,
    InMemoryVectorStoreAdapter,
    LocalEmbeddingProvider,
    ProductionEmbeddingProvider,
    SemanticCacheManager,
    create_semantic_cache_manager,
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

    async def test_missing_evidence_timestamp_fails_closed(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        evidence = EvidenceRecord(
            evidence_id="missing-fetch-time",
            domain="destination",
            provider_status="AVAILABLE",
            fetched_at=None,
        )
        self.assertEqual(mgr.calculate_composite_ttl([evidence]), 0)
        key = mgr.build_cache_key("tenant_missing_time", "user_missing_time", "Lisbon")
        self.assertFalse(await mgr.store(key, "Unverifiable freshness", [], [evidence]))

    async def test_store_refuses_empty_evidence(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        key = mgr.build_cache_key("tenant_no_evidence", "user_no_evidence", "Lisbon")
        self.assertFalse(await mgr.store(key, "No evidence itinerary", [], []))

    async def test_store_refuses_stale_or_unavailable_evidence(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        key = mgr.build_cache_key("tenant_unavailable", "user_unavailable", "Lisbon")
        evidence = EvidenceRecord(
            evidence_id="unavailable-provider",
            domain="destination",
            provider_status="UNAVAILABLE",
            fetched_at=datetime.now(UTC),
        )
        self.assertFalse(await mgr.store(key, "Unavailable source itinerary", [], [evidence]))

    async def test_expired_evidence_never_receives_minimum_sixty_second_ttl(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        now = datetime.now(UTC)
        expired = EvidenceRecord(
            evidence_id="expired-flight",
            domain="flight",
            provider_status="AVAILABLE",
            fetched_at=now - timedelta(hours=25),
        )
        self.assertEqual(mgr.calculate_composite_ttl([expired], now=now), 0)
        key = mgr.build_cache_key("tenant_ttl", "user_ttl", "Flight to Rome")
        stored = await mgr.store(key, "Stale flight itinerary", [], [expired])
        self.assertFalse(stored)

    async def test_explicit_evidence_expiry_shortens_domain_ttl(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        now = datetime.now(UTC)
        evidence = EvidenceRecord(
            evidence_id="short-lived",
            domain="destination",
            provider_status="AVAILABLE",
            fetched_at=now,
            expires_at=now + timedelta(seconds=17),
        )
        self.assertLessEqual(mgr.calculate_composite_ttl([evidence], now=now), 17)

    async def test_prompt_version_invalidation_is_tenant_scoped(self) -> None:
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=True)
        key_a = mgr.build_cache_key("tenant_a", "user_a", "Tokyo")
        key_b = mgr.build_cache_key("tenant_b", "user_b", "Tokyo")
        evidence = [
            EvidenceRecord(
                evidence_id="e1",
                domain="destination",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]
        await mgr.store(key_a, "Tenant A", [], evidence)
        await mgr.store(key_b, "Tenant B", [], evidence)
        removed = await mgr.invalidate_prompt_version("tenant_a", key_a.prompt_version_id)
        self.assertEqual(removed, 1)
        self.assertIsNone(await mgr.lookup(key_a))
        self.assertIsNotNone(await mgr.lookup(key_b))

    async def test_cache_key_rejects_empty_scope_and_query(self) -> None:
        mgr = SemanticCacheManager()
        with self.assertRaises(ValueError):
            mgr.build_cache_key("", "user", "query")
        with self.assertRaises(ValueError):
            mgr.build_cache_key("tenant", "user", "   ")

    async def test_shadow_mode_never_serves_cached_payload(self) -> None:
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=False, shadow_mode=True)
        key = mgr.build_cache_key("tenant_shadow", "user_shadow", "Kyoto weekend")
        evidence = [
            EvidenceRecord(
                evidence_id="e-shadow",
                domain="destination",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]
        self.assertTrue(await mgr.store(key, "Candidate only", [], evidence))
        self.assertIsNone(await mgr.lookup(key))
        candidate = await mgr.lookup_shadow_candidate(key)
        self.assertIsNotNone(candidate)
        if candidate:
            self.assertEqual(candidate.synthesized_text, "Candidate only")

    async def test_cache_control_no_cache_bypasses_lookup(self) -> None:
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=True)
        key = mgr.build_cache_key("tenant_no_cache", "user_no_cache", "Osaka")
        evidence = [
            EvidenceRecord(
                evidence_id="e-no-cache",
                domain="destination",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]
        await mgr.store(key, "Cached output", [], evidence)
        self.assertIsNone(await mgr.lookup(key, cache_control_no_cache=True))

    async def test_malformed_serialized_evidence_timestamp_fails_closed(self) -> None:
        mgr = SemanticCacheManager(enabled=True)
        ttl = mgr.calculate_composite_ttl([{"domain": "flight", "fetched_at": "not-a-timestamp"}])
        self.assertEqual(ttl, 0)

    async def test_expired_hit_is_deleted_with_tenant_scope(self) -> None:
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=True)
        key = mgr.build_cache_key("tenant_expired", "user_expired", "Flight to Bern")
        payload = {
            "itinerary_id": "itin_expired",
            "tenant_id": key.tenant_id,
            "user_id": key.user_id,
            "query_text": key.query_text,
            "synthesized_text": "Expired itinerary",
            "claims": [],
            "evidence_records": [],
            "created_at_iso": datetime.now(UTC).isoformat(),
            "min_expires_at_iso": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        }
        vector = await mgr.embedding_provider.generate_embedding(key.query_text)
        await store.upsert(
            key.tenant_id,
            vector,
            {"tenant_id": key.tenant_id, **key.to_lookup_filter(), "payload": payload},
        )
        self.assertIsNone(await mgr.lookup(key))
        self.assertEqual(store._store, {})

    async def test_semantic_match_can_reuse_different_query_wording(self) -> None:
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=True)
        key = mgr.build_cache_key("tenant_semantic", "user_semantic", "Plan a trip to Tokyo")
        evidence = [
            EvidenceRecord(
                evidence_id="e-semantic",
                domain="destination",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]
        await mgr.store(key, "Tokyo itinerary", [], evidence)
        entry = next(iter(store._store.values()))
        entry["metadata"]["payload"]["query_text"] = "Create a Tokyo travel plan"
        result = await mgr.lookup(key)
        self.assertIsNotNone(result)
        if result:
            self.assertEqual(result.synthesized_text, "Tokyo itinerary")

    # Section 5 Gap Remediation Unit Tests

    async def test_section_5_gap_1_and_2_factory_and_production_embedding_provider(self) -> None:
        """Verify real API embeddings and fail-closed behavior without credentials."""
        with self.assertRaises(RuntimeError):
            await ProductionEmbeddingProvider(
                "text-embedding-3-small", api_key=""
            ).generate_embedding("Test embedding query")

        def embedding_response(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/embeddings")
            return httpx.Response(
                200,
                json={"data": [{"embedding": [0.25] * 1536}]},
            )

        prod_emb = ProductionEmbeddingProvider(
            "text-embedding-3-small",
            api_base_url="https://embedding.example/v1",
            api_key="test-key",
            transport=httpx.MockTransport(embedding_response),
        )
        vec = await prod_emb.generate_embedding("Test embedding query")
        self.assertEqual(len(vec), 1536)
        self.assertAlmostEqual(sum(value * value for value in vec), 1.0, places=6)

        mgr_inmem = create_semantic_cache_manager(
            vector_provider="in_memory",
            embedding_model="text-embedding-3-small",
            similarity_threshold=0.92,
            enabled=True,
        )
        self.assertTrue(mgr_inmem.enabled)
        self.assertEqual(mgr_inmem.similarity_threshold, 0.92)
        self.assertIsInstance(mgr_inmem.vector_store, InMemoryVectorStoreAdapter)

        unavailable_manager = SemanticCacheManager(
            embedding_provider=ProductionEmbeddingProvider(api_key=""),
            enabled=True,
            shadow_mode=False,
        )
        unavailable_key = unavailable_manager.build_cache_key("tenant_embed", "user_embed", "Kyoto")
        self.assertIsNone(await unavailable_manager.lookup(unavailable_key))

    async def test_section_5_gap_3_and_5_event_driven_invalidation_consumer(self) -> None:
        """Verify invalidation consumer for user preferences, prompt updates, credentials, and purges."""
        store = InMemoryVectorStoreAdapter()
        mgr = SemanticCacheManager(vector_store=store, enabled=True)
        consumer = SemanticCacheInvalidationConsumer(cache_manager=mgr)

        key_v1 = mgr.build_cache_key("t_inv", "u_inv", "Trip to Rome", prompt_version_id="v1.0")
        key_v2 = mgr.build_cache_key("t_inv", "u_inv", "Trip to Rome", prompt_version_id="v2.0")
        evidence = [
            EvidenceRecord(
                evidence_id="e1",
                domain="flight",
                provider_status="AVAILABLE",
                fetched_at=datetime.now(UTC),
            )
        ]

        await mgr.store(key_v1, "Rome V1", [], evidence)
        await mgr.store(key_v2, "Rome V2", [], evidence)

        # Test prompt.version.released purging superseded prompt version
        purged = await consumer.handle_event(
            "com.travelbrain.system.prompt.updated",
            {"tenant_id": "t_inv", "active_prompt_version_id": "v2.0"},
        )
        self.assertEqual(purged, 1)
        self.assertIsNone(await mgr.lookup(key_v1))
        self.assertIsNotNone(await mgr.lookup(key_v2))

        # Test user.preferences.updated purging user cache
        purged_u = await consumer.handle_event(
            "user.preferences.updated",
            {"tenant_id": "t_inv", "user_id": "u_inv"},
        )
        self.assertEqual(purged_u, 1)
        self.assertIsNone(await mgr.lookup(key_v2))
        with self.assertRaises(ValueError):
            await consumer.handle_event("user.preferences.updated", {"user_id": "u_inv"})

        key_other_user = mgr.build_cache_key("t_privacy", "u_other", "Trip to Seoul")
        key_target_user = mgr.build_cache_key("t_privacy", "u_target", "Trip to Seoul")
        await mgr.store(key_other_user, "Other user", [], evidence)
        await mgr.store(key_target_user, "Target user", [], evidence)
        tenant_purged = await consumer.handle_event(
            "tenant.privacy.purge_requested",
            {"tenant_id": "t_privacy", "user_id": "u_target"},
        )
        self.assertEqual(tenant_purged, 2)
        self.assertIsNone(await mgr.lookup(key_other_user))
        self.assertIsNone(await mgr.lookup(key_target_user))

    async def test_section_5_gap_4_structured_shadow_telemetry_and_benchmark(self) -> None:
        """Verify shadow telemetry evaluation, claim parity score, and benchmark evaluation."""
        mgr = SemanticCacheManager(enabled=False, shadow_mode=True, similarity_threshold=0.90)
        payload = CachedItineraryPayload(
            itinerary_id="itin_shadow",
            tenant_id="t_shad",
            user_id="u_shad",
            query_text="Paris weekend",
            synthesized_text="Eiffel Tower visit and Louvre museum tour",
            claims=[{"text": "Visit Eiffel Tower"}, {"text": "Tour Louvre museum"}],
            evidence_records=[],
            created_at_iso=datetime.now(UTC).isoformat(),
            min_expires_at_iso=(datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            cosine_similarity_score=0.96,
        )

        record = mgr.evaluate_shadow_telemetry(
            cached_payload=payload,
            live_synthesized_text="Visit Eiffel Tower and Louvre museum tour in Paris",
            live_claims=[{"text": "Visit Eiffel Tower"}, {"text": "Tour Louvre museum"}],
            live_latency_ms=450.0,
            live_cost_usd=0.015,
        )

        self.assertEqual(record.claim_parity_score, 1.0)
        self.assertTrue(record.pass_14day_benchmark)
        self.assertEqual(record.latency_saved_ms, 450.0)
        await mgr.persist_shadow_telemetry(record)
        from services.common.db_repositories.connections import _in_memory_db

        stored_records = _in_memory_db.get("semantic_cache_shadow_telemetry", [])
        self.assertTrue(any(item["cache_id"] == "itin_shadow" for item in stored_records))
        self.assertNotIn("query_text", stored_records[-1])

    async def test_security_bypass_detects_discount_and_tenant_security_policy(self) -> None:
        mgr = SemanticCacheManager(enabled=True, shadow_mode=False)
        self.assertTrue(
            mgr.detect_corporate_discount(
                "Book with this promo code",
                preferences={"promo_code": "SAVE10"},
            )
        )
        self.assertTrue(
            mgr.detect_active_travel_advisories(
                "Trip planning", {"provider_metadata": {"safety": "Emergency alert active"}}
            )
        )
        key = mgr.build_cache_key("tenant_strict", "user_strict", "Tokyo")
        self.assertIsNone(await mgr.lookup(key, security_tier="HIGH_COMPLIANCE"))
        self.assertIsNone(await mgr.lookup(key, has_corporate_discount=True))

    async def test_section_5_gap_6_detect_active_travel_advisories(self) -> None:
        """Verify detection of travel advisories and safety alerts in query and evidence."""
        mgr = SemanticCacheManager()

        self.assertTrue(mgr.detect_active_travel_advisories("Travel to area with level 4 warning"))
        self.assertTrue(
            mgr.detect_active_travel_advisories(
                "Trip to Paris",
                evidence_by_domain={"requirements": "Entry restriction: visa required"},
            )
        )
        self.assertFalse(mgr.detect_active_travel_advisories("Standard sightseeing tour in Tokyo"))
