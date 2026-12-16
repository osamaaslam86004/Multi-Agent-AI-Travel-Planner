"""
Unit tests for Provider Platform Foundation Step 7 & Step 8
(Quality Scoring, Cost Accounting, Usage Tracking, Cache Key Standardization, TTLs, and Provenance).
"""

import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from services.common import db
from services.common.providers import (
    CacheInvalidator,
    CacheKeyManager,
    CostCatalog,
    DomainTTL,
    PricingModel,
    ProvenanceTracker,
    ProviderQualityEvaluator,
    ProviderUsageTracker,
    QualityDimension,
)
from services.common.schemas import ProviderResult


class TestProviderStep7Step8(unittest.IsolatedAsyncioTestCase):
    """Test suite asserting acceptance criteria for Step 7 and Step 8 of Phase 5.0."""

    def setUp(self) -> None:
        self._db_patcher = patch.object(
            db, "init_db_pool", AsyncMock(return_value=None)
        )
        self._db_patcher.start()
        self.quality_evaluator = ProviderQualityEvaluator()
        self.cost_catalog = CostCatalog()
        self.usage_tracker = ProviderUsageTracker()
        self.cache_key_manager = CacheKeyManager()
        self.cache_invalidator = CacheInvalidator()
        self.provenance_tracker = ProvenanceTracker()

    def tearDown(self) -> None:
        self._db_patcher.stop()

    def test_explainable_reproducible_quality_scoring(self) -> None:
        """Step 7 Acceptance: Quality score is reproducible from stored components and explainable."""
        res = ProviderResult(
            text="Tokyo hotel recommendations: Grand Hyatt $300/night",
            source="tavily_mcp",
            provider_id="tavily_mcp",
            provider_name="Tavily MCP Server",
            degraded=False,
            is_stale=False,
            fetched_at="2026-12-11T00:00:00Z",
            structured_data={"hotels": [{"name": "Grand Hyatt"}]},
        )
        eval_res = self.quality_evaluator.evaluate(res=res, domain="hotel")
        self.assertEqual(eval_res.provider_id, "tavily_mcp")
        self.assertEqual(eval_res.domain, "hotel")
        self.assertGreaterEqual(eval_res.overall_score, 0.8)
        # Check component scores
        comp_schema = eval_res.component_scores[QualityDimension.SCHEMA_VALIDITY.value]
        self.assertEqual(comp_schema.score, 1.0)
        self.assertEqual(comp_schema.reason_code, "VALID_STRUCTURED_SCHEMA")
        comp_auth = eval_res.component_scores[QualityDimension.SOURCE_AUTHORITY.value]
        self.assertEqual(comp_auth.score, 0.9)
        self.assertEqual(comp_auth.reason_code, "VERIFIED_PRIMARY_API")

    def test_missing_cost_data_remains_null_not_fabricated_zero(self) -> None:
        """Step 7 Acceptance: Unknown cost data remains None (null), NOT fabricated zero."""
        cost = self.cost_catalog.calculate_cost(
            domain="custom_domain",
            provider_id="unknown_provider",
            operation="unpriced_op",
            quantity=5,
        )
        self.assertEqual(cost.pricing_model, PricingModel.UNKNOWN)
        self.assertIsNone(cost.estimated_cost)  # Null, not Decimal("0")
        self.assertIsNone(cost.actual_cost)  # Null, not Decimal("0")
        # Known pricing models return Decimal values
        flight_cost = self.cost_catalog.calculate_cost(
            domain="flight",
            provider_id="aviationstack_mcp",
            operation="search",
            quantity=2,
        )
        self.assertEqual(flight_cost.pricing_model, PricingModel.PER_REQUEST)
        self.assertEqual(flight_cost.estimated_cost, Decimal("0.0200"))
        self.assertEqual(flight_cost.actual_cost, Decimal("0.0200"))

    def test_idempotent_usage_recording_and_bounded_metrics(self) -> None:
        """Step 7 Acceptance: Every provider call can be traced; writes are idempotent; metrics use bounded labels."""
        rec1 = self.usage_tracker.record_usage(
            tenant_id="tenant_a",
            provider_id="aviationstack_mcp",
            domain="flight",
            operation="search",
            idempotency_key="idem_usg_12345",
            trip_id="trip_99",
            correlation_id="cor_99",
        )
        self.assertIsNotNone(rec1)
        self.assertEqual(rec1.tenant_id, "tenant_a")
        # Duplicate write with same idempotency key is suppressed
        rec2 = self.usage_tracker.record_usage(
            tenant_id="tenant_a",
            provider_id="aviationstack_mcp",
            domain="flight",
            operation="search",
            idempotency_key="idem_usg_12345",
            trip_id="trip_99",
        )
        self.assertIsNone(rec2)
        # Aggregated metrics check
        metrics = self.usage_tracker.get_aggregated_metrics(domain="flight")
        self.assertEqual(len(metrics), 1)
        self.assertEqual(metrics[0]["total_calls"], 1)
        self.assertEqual(metrics[0]["provider_id"], "aviationstack_mcp")
        self.assertNotIn("trip_id", metrics[0])  # No high-cardinality tags

    def test_standardized_tenant_cache_keys_pii_redaction_and_ttls(self) -> None:
        """Step 8 Acceptance: Tenant cache namespaces are isolated; PII/secrets hashed; TTLs standardized."""
        key_a = self.cache_key_manager.build_cache_key(
            tenant_id="tenant_alpha",
            domain="flight",
            provider_id="aviationstack_mcp",
            request_params={"query": "Flight for john.doe@example.com to SFO"},
        )
        key_b = self.cache_key_manager.build_cache_key(
            tenant_id="tenant_beta",
            domain="flight",
            provider_id="aviationstack_mcp",
            request_params={"query": "Flight for john.doe@example.com to SFO"},
        )
        self.assertTrue(
            key_a.startswith("flight:cache:tenant_alpha:aviationstack_mcp:")
        )
        self.assertTrue(key_b.startswith("flight:cache:tenant_beta:aviationstack_mcp:"))
        self.assertNotEqual(key_a, key_b)
        self.assertNotIn("john.doe@example.com", key_a)  # PII redacted and hashed
        # Verify domain TTL policy
        self.assertEqual(
            self.cache_key_manager.get_default_ttl("flight"), DomainTTL.FLIGHT
        )  # 86400s
        self.assertEqual(
            self.cache_key_manager.get_default_ttl("hotel"), DomainTTL.HOTEL
        )  # 43200s
        self.assertEqual(
            self.cache_key_manager.get_default_ttl("destination"), DomainTTL.DESTINATION
        )  # 604800s

    def test_cache_invalidation_tokens_on_policy_or_credential_changes(self) -> None:
        """Step 8 Acceptance: Cache invalidation tokens bump on credential rotation or policy change."""
        tok1 = self.cache_invalidator.get_invalidation_token(
            "tenant_a", "flight", "aviationstack_mcp"
        )
        self.cache_invalidator.invalidate_on_credentials_rotation("aviationstack_mcp")
        tok2 = self.cache_invalidator.get_invalidation_token(
            "tenant_a", "flight", "aviationstack_mcp"
        )
        self.assertNotEqual(tok1, tok2)

    async def test_provenance_payload_hashing_and_bounded_source_references(
        self,
    ) -> None:
        """Step 8 Acceptance: Provenance stores payload hash and bounded source reference without secrets."""
        raw_payload = {"flights": [{"flight_no": "AA100", "price": 350.0}]}
        raw_ref = "Search via AviationStack API (user email: test@domain.com)"
        record = self.provenance_tracker.create_provenance_record(
            trip_id="trip_prov_1",
            tenant_id="tenant_prov_a",
            provider_name="AviationStack MCP",
            domain="flight",
            fetch_status="live",
            latency_ms=120.5,
            raw_payload=raw_payload,
            source_reference=raw_ref,
        )
        self.assertEqual(record.trip_id, "trip_prov_1")
        self.assertEqual(len(record.raw_payload_hash), 64)  # Valid SHA-256
        self.assertNotIn(
            "test@domain.com", record.bounded_source_reference
        )  # PII redacted
        self.assertIn("[REDACTED_EMAIL]", record.bounded_source_reference)
        # Record to DB helper
        pid = await self.provenance_tracker.record_provenance(record)
        self.assertIsNotNone(pid)


if __name__ == "__main__":
    unittest.main()
