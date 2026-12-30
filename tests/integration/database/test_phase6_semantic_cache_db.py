"""Database Integration Tests for Enterprise Semantic Cache RLS & Persistence (Phase 6)."""

from unittest import IsolatedAsyncioTestCase

from services.common.db_repositories.semantic_cache import (
    db_purge_semantic_cache_for_tenant,
    db_save_semantic_cache_entry,
)


class TestSemanticCacheDB(IsolatedAsyncioTestCase):
    async def test_semantic_cache_db_repository_fallback(self) -> None:
        # Test DB persistence function under fallback or active pool
        cache_id = await db_save_semantic_cache_entry(
            tenant_id="tenant_test_rls",
            user_id="usr_123",
            preference_hash="hash_abc",
            prompt_version_id="v2.4",
            query_text="3 days in Osaka",
            query_vector=[0.1] * 1536,
            payload_dict={"test": "data"},
            min_expires_at_iso="2026-12-31T23:59:59Z",
        )
        self.assertIsNotNone(cache_id)
        self.assertTrue(cache_id.startswith("cache_"))

        purged = await db_purge_semantic_cache_for_tenant("tenant_test_rls")
        self.assertIsInstance(purged, int)
