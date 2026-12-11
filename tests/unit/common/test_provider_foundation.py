"""
Unit tests for Provider Platform Foundation (Step 1 - Step 4).
Tests catalog, interfaces, contracts, exceptions, deterministic selection, policies, deadline budgeting, and resilience failover.
"""

import asyncio
import unittest
from decimal import Decimal

from services.common.provider_models import (
    FlightSearchRequest,
)
from services.common.providers import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    ErrorClassification,
    ExcludedReasonCode,
    FakeProviderAdapter,
    HealthState,
    ProviderCapabilityUnsupportedError,
    ProviderContext,
    ProviderCredentialError,
    ProviderExecutionError,
    ProviderRegistry,
    ProviderTimeoutError,
    TenantProviderPolicy,
    classify_error,
    global_policy_manager,
)


class TestProviderPlatformFoundation(unittest.IsolatedAsyncioTestCase):
    """Test suite asserting acceptance criteria for Step 1 through Step 4 of Phase 5.0."""

    def setUp(self) -> None:
        self.registry = ProviderRegistry()
        self.selection_engine = self.registry.selection_engine
        self.execution_engine = self.registry.execution_engine

    async def test_fake_provider_registration_and_execution_without_external_dependencies(
        self,
    ) -> None:
        """Step 2 Acceptance: A fake provider can be registered and executed without Redis, HTTP, MCP or DB dependencies."""
        fake_adapter = self.registry.register_fake(
            provider_id="mock_flight_provider",
            domain="flight",
            capabilities=["flight.search", "flight.status"],
        )
        self.assertEqual(fake_adapter.provider_id, "mock_flight_provider")
        self.assertEqual(fake_adapter.domain, "flight")
        self.assertIn("flight.search", fake_adapter.capabilities)

        # Validate credentials
        cred_res = await fake_adapter.validate_credentials()
        self.assertTrue(cred_res.is_valid)
        self.assertEqual(cred_res.status, CredentialStatus.VALID)

        # Probe health
        health = await fake_adapter.health_check()
        self.assertEqual(health.status, HealthState.HEALTHY)
        self.assertEqual(health.diagnostic_code, "OK")

        # Execute search operation via registry
        ctx = ProviderContext(tenant_id="tenant_test_1", currency="USD")
        req = FlightSearchRequest(destination="SFO", max_budget=Decimal("500.00"))
        res = await self.registry.execute_operation(
            domain="flight",
            operation="search",
            request=req,
            context=ctx,
        )
        self.assertIsNotNone(res)
        self.assertFalse(res.degraded)
        self.assertIn("tenant_test_1", res.text)
        self.assertEqual(res.provider_id, "mock_flight_provider")

        # Teardown
        await fake_adapter.close()
        self.assertTrue(fake_adapter._is_closed)

    async def test_capability_catalog_matrix_and_filtering(self) -> None:
        """Step 1 Acceptance: Provider inventory maintains explicit capability list and supports filtering."""
        fake_adapter = self.registry.register_fake(
            provider_id="mock_hotel_provider",
            domain="hotel",
            capabilities=["hotel.search", "hotel.recommendations"],
        )
        matrix = self.registry.get_capability_matrix(domain="hotel")
        self.assertIn("mock_hotel_provider", matrix)
        self.assertIn("hotel.search", matrix["mock_hotel_provider"])
        cap_meta = matrix["mock_hotel_provider"]["hotel.search"]
        self.assertIsInstance(cap_meta, CapabilityMetadata)
        self.assertEqual(cap_meta.status, CapabilityStatus.SUPPORTED)

        self.assertTrue(fake_adapter.supports_capability("hotel.search"))
        self.assertFalse(fake_adapter.supports_capability("hotel.unsupported_op"))

    async def test_unsupported_operation_rejection_before_execution(self) -> None:
        """Step 1 Acceptance: Unsupported operations are rejected before network calls."""
        fake_adapter = FakeProviderAdapter(
            provider_id="limited_weather_provider",
            domain="weather",
            supported_capabilities=["weather.search"],
        )
        self.registry.register(fake_adapter)

        # Attempting unsupported operation raises ProviderCapabilityUnsupportedError
        with self.assertRaises(ProviderCapabilityUnsupportedError) as cm:
            await self.registry.execute_operation(
                domain="weather",
                operation="weather.historical_archive",
                provider_id="limited_weather_provider",
                context=ProviderContext(tenant_id="tenant_a"),
            )
        self.assertEqual(cm.exception.error_code, "CAPABILITY_UNSUPPORTED")

    async def test_duplicate_provider_id_registration_rejection(self) -> None:
        """Step 3 Acceptance: Reject duplicate provider IDs at startup/registration."""
        fake1 = FakeProviderAdapter(provider_id="dup_provider", domain="flight")
        fake2 = FakeProviderAdapter(provider_id="dup_provider", domain="flight")

        self.registry.register(fake1)
        with self.assertRaises(ValueError) as cm:
            self.registry.register(fake2, allow_override=False)
        self.assertIn("Duplicate provider registration rejected", str(cm.exception))

    async def test_deterministic_provider_selection_ordering(self) -> None:
        """Step 3 Acceptance: Provider selection ordering is reproducible and explainable."""
        # Register 3 providers for hotel domain
        h1 = self.registry.register_fake(
            provider_id="hotel_tier_3_low",
            domain="hotel",
            capabilities=["hotel.search"],
        )
        h2 = self.registry.register_fake(
            provider_id="hotel_tier_1_high",
            domain="hotel",
            capabilities=["hotel.search"],
        )
        h3 = self.registry.register_fake(
            provider_id="hotel_tier_2_mid",
            domain="hotel",
            capabilities=["hotel.search"],
        )

        policy = TenantProviderPolicy(
            tenant_id="tenant_prio",
            custom_priority_weights={
                "hotel_tier_1_high": 200.0,
                "hotel_tier_2_mid": 100.0,
                "hotel_tier_3_low": 50.0,
            },
        )
        global_policy_manager.register_policy(policy)

        ctx = ProviderContext(tenant_id="tenant_prio")
        eligible, diagnostics = await self.selection_engine.resolve_eligible_adapters(
            registry=self.registry,
            domain="hotel",
            operation="search",
            context=ctx,
        )

        self.assertEqual(len(eligible), 3)
        self.assertEqual(eligible[0].provider_id, "hotel_tier_1_high")
        self.assertEqual(eligible[1].provider_id, "hotel_tier_2_mid")
        self.assertEqual(eligible[2].provider_id, "hotel_tier_3_low")

    async def test_pinning_authorization_and_unauthorized_pinning_rejection(
        self,
    ) -> None:
        """Step 3 Acceptance: Pinning works for authorized context and is rejected for unauthorized context."""
        p1 = self.registry.register_fake(provider_id="prov_a", domain="flight")
        p2 = self.registry.register_fake(provider_id="prov_b_pinned", domain="flight")

        # 1. Unauthorized pinning attempt
        unauth_ctx = ProviderContext(
            tenant_id="default",
            user_id="end_user_1",
            policy_snapshot={
                "pinned_provider_id": "prov_b_pinned",
                "allow_pinning": False,
            },
        )
        (
            eligible_unauth,
            diag_unauth,
        ) = await self.selection_engine.resolve_eligible_adapters(
            registry=self.registry,
            domain="flight",
            operation="search",
            context=unauth_ctx,
        )
        self.assertIn("prov_b_pinned", diag_unauth.excluded_providers)
        self.assertEqual(
            diag_unauth.excluded_providers["prov_b_pinned"],
            ExcludedReasonCode.PINNING_UNAUTHORIZED,
        )

        # 2. Authorized pinning attempt
        auth_ctx = ProviderContext(
            tenant_id="default",
            user_id="admin",
            policy_snapshot={
                "pinned_provider_id": "prov_b_pinned",
                "allow_pinning": True,
            },
        )
        (
            eligible_auth,
            diag_auth,
        ) = await self.selection_engine.resolve_eligible_adapters(
            registry=self.registry,
            domain="flight",
            operation="search",
            context=auth_ctx,
        )
        self.assertEqual(eligible_auth[0].provider_id, "prov_b_pinned")

    async def test_error_classification_transient_vs_non_transient(self) -> None:
        """Step 4 Acceptance: Errors are classified into transient vs non-transient."""
        # Timeout -> Transient
        c1, t1, _ = classify_error(TimeoutError("Timeout"))
        self.assertEqual(c1, ErrorClassification.TIMEOUT)
        self.assertTrue(t1)

        # Auth Error -> Non-transient
        c2, t2, _ = classify_error(ProviderCredentialError("Invalid Key"))
        self.assertEqual(c2, ErrorClassification.AUTH_ERROR)
        self.assertFalse(t2)

    async def test_agent_deadline_enforcement_and_timeout(self) -> None:
        """Step 4 Acceptance: All adapters obey common deadlines; timeout raised when deadline exceeded."""
        slow_adapter = FakeProviderAdapter(
            provider_id="slow_provider",
            domain="flight",
            is_transient_failure=True,  # Causes timeout error
        )
        self.registry.register(slow_adapter)

        # Execution with tiny deadline should raise ProviderExecutionError or ProviderTimeoutError
        ctx = ProviderContext(tenant_id="default", deadline_seconds=0.01)
        with self.assertRaises((ProviderExecutionError, ProviderTimeoutError)):
            await self.registry.execute_operation(
                domain="flight",
                operation="search",
                context=ctx,
                max_retries=1,
            )

    async def test_cancellation_propagation_without_swallowing(self) -> None:
        """Step 4 Acceptance: Cancellation and asyncio.CancelledError propagate promptly."""

        class CancellingAdapter(FakeProviderAdapter):
            async def execute(self, **kwargs):
                raise asyncio.CancelledError("User cancelled workflow")

        cancelling_adapter = CancellingAdapter(
            provider_id="cancelling_provider", domain="weather"
        )
        self.registry.register(cancelling_adapter)

        ctx = ProviderContext(tenant_id="default")
        with self.assertRaises(asyncio.CancelledError):
            await self.registry.execute_operation(
                domain="weather",
                operation="search",
                context=ctx,
            )

    async def test_multi_tier_failover_execution_and_execution_report(self) -> None:
        """Step 4 Acceptance: Multi-tier failover executes seamlessly and attaches execution report."""
        # Tier 1 fails, Tier 2 succeeds
        tier1 = self.registry.register_fake(
            provider_id="flight_tier_1_failing",
            domain="flight",
            is_transient_failure=True,
        )
        tier2 = self.registry.register_fake(
            provider_id="flight_tier_2_success",
            domain="flight",
            mock_response_text="Tier 2 flight offer OK",
        )

        policy = TenantProviderPolicy(
            tenant_id="tenant_failover",
            custom_priority_weights={
                "flight_tier_1_failing": 200.0,
                "flight_tier_2_success": 100.0,
            },
        )
        global_policy_manager.register_policy(policy)

        ctx = ProviderContext(tenant_id="tenant_failover")
        res = await self.registry.execute_operation(
            domain="flight",
            operation="search",
            context=ctx,
            max_retries=0,  # Fail fast to Tier 2
        )

        self.assertIsNotNone(res)
        self.assertEqual(res.provider_id, "flight_tier_2_success")
        self.assertIn("Tier 2 flight offer OK", res.text)
        self.assertIn("execution_report", res.structured_data)
        report = res.structured_data["execution_report"]
        self.assertTrue(report["success"])
        self.assertEqual(report["selected_provider_id"], "flight_tier_2_success")
        self.assertGreaterEqual(len(report["attempts"]), 2)


if __name__ == "__main__":
    unittest.main()
