"""
Unit tests for Provider Platform Foundation Step 5 & Step 6
(Health, Credentials, Lifecycle, Rate Limits, Quota & Enablement Policy).
"""

import unittest

from services.common.providers import (
    CredentialStatus,
    CredentialValidationResult,
    FakeProviderAdapter,
    HealthProbeResult,
    HealthState,
    ProviderContext,
    ProviderRegistry,
)
from services.common.providers.credentials import (
    redact_secrets,
    validate_provider_credentials,
)
from services.common.providers.health import ProviderHealthMonitor
from services.common.providers.limits import RateLimiter
from services.common.providers.quota import QuotaManager
from services.common.providers.selection import ExcludedReasonCode, SelectionEngine


class FailingCredentialsAdapter(FakeProviderAdapter):
    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.INVALID,
            provider_id=self.provider_id,
            is_valid=False,
            message="Invalid API Key: gsk_1234567890abcdefsecretkey",
        )


class UnhealthyProbeAdapter(FakeProviderAdapter):
    async def health_check(self) -> HealthProbeResult:
        return HealthProbeResult(
            provider_id=self.provider_id,
            domain=self.domain,
            status=HealthState.UNHEALTHY,
            diagnostic_code="UPSTREAM_UNAVAILABLE_key_sk_9876543210secret",
        )


class TestProviderStep5Step6(unittest.IsolatedAsyncioTestCase):
    """Test suite asserting acceptance criteria for Step 5 & Step 6 of Phase 5.0."""

    def setUp(self) -> None:
        self.registry = ProviderRegistry()
        self.health_monitor = ProviderHealthMonitor(
            cache_ttl_seconds=1.0, cooldown_seconds=2.0
        )
        self.rate_limiter = RateLimiter(max_bounded_keys=100)
        self.quota_manager = QuotaManager(max_concurrent_per_tenant=2)
        self.selection_engine = SelectionEngine()

    async def test_secret_redaction_and_safe_credential_validation(self) -> None:
        """Step 5 Acceptance: Invalid credentials produce a safe status and no secret leakage."""
        raw_err = (
            "Failed with gsk_abcdef1234567890secret and AIzaSy1234567890secret key"
        )
        redacted = redact_secrets(raw_err)
        self.assertNotIn("1234567890secret", redacted)
        self.assertIn("gsk_abcd***REDACTED***", redacted)
        self.assertIn("AIzaSy12***REDACTED***", redacted)

        adapter = FailingCredentialsAdapter(provider_id="failing_prov", domain="flight")
        cred_res = await validate_provider_credentials(adapter)
        self.assertFalse(cred_res.is_valid)
        self.assertEqual(cred_res.status, CredentialStatus.INVALID)
        self.assertNotIn("secretkey", cred_res.message)
        self.assertIn("gsk_1234***REDACTED***", cred_res.message)

    async def test_health_monitoring_caching_and_cooldown_snapshot(self) -> None:
        """Step 5 Acceptance: Health checks are cached, generate snapshots, and handle cooldowns."""
        adapter = UnhealthyProbeAdapter(provider_id="unhealthy_prov", domain="hotel")

        # Probe 1
        snap1 = await self.health_monitor.probe_health(adapter)
        self.assertEqual(snap1.status, HealthState.UNHEALTHY)
        self.assertNotIn("9876543210secret", snap1.safe_reason)
        self.assertTrue(snap1.is_in_cooldown)
        self.assertIsNotNone(snap1.cooldown_expiry_at)

        # Probe 2 (cached, in cooldown)
        snap2 = await self.health_monitor.probe_health(adapter)
        self.assertEqual(snap1.last_checked_at, snap2.last_checked_at)
        self.assertTrue(snap2.is_in_cooldown)

        # Snapshot retrieval
        retrieved = self.health_monitor.get_snapshot("unhealthy_prov")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.provider_id, "unhealthy_prov")

    async def test_shutdown_closes_all_adapter_resources(self) -> None:
        """Step 5 Acceptance: Shutdown closes all adapter resources."""
        f1 = self.registry.register_fake(provider_id="close_prov_1", domain="flight")
        f2 = self.registry.register_fake(provider_id="close_prov_2", domain="hotel")

        self.assertFalse(f1._is_closed)
        self.assertFalse(f2._is_closed)

        await self.registry.close_all()

        self.assertTrue(f1._is_closed)
        self.assertTrue(f2._is_closed)

    async def test_rate_limiting_and_quota_isolation_between_tenants(self) -> None:
        """Step 6 Acceptance: Concurrent requests cannot exceed token bucket/quota; tenant A cannot consume tenant B quota."""
        # 1. Rate limiter window check
        domain, pid = "flight", "mock_prov"

        # Tenant A uses 2 allowed calls under 2 RPM
        allowed1, _ = await self.rate_limiter.check_rate_limit(
            domain, pid, tenant_id="tenant_A", limit_rpm=2
        )
        allowed2, _ = await self.rate_limiter.check_rate_limit(
            domain, pid, tenant_id="tenant_A", limit_rpm=2
        )
        allowed3, retry_after = await self.rate_limiter.check_rate_limit(
            domain, pid, tenant_id="tenant_A", limit_rpm=2
        )

        self.assertTrue(allowed1)
        self.assertTrue(allowed2)
        self.assertFalse(allowed3)
        self.assertGreater(retry_after, 0.0)

        # Tenant B remains unblocked by Tenant A's usage
        allowed_b, _ = await self.rate_limiter.check_rate_limit(
            domain, pid, tenant_id="tenant_B", limit_rpm=2
        )
        self.assertTrue(
            allowed_b, "Tenant B must not be rate limited by Tenant A usage"
        )

        # 2. Quota Manager check
        res_a1 = await self.quota_manager.reserve_quota(
            tenant_id="tenant_A", provider_id=pid, domain=domain, request_id="req_a1"
        )
        res_a2 = await self.quota_manager.reserve_quota(
            tenant_id="tenant_A", provider_id=pid, domain=domain, request_id="req_a2"
        )
        res_a3 = await self.quota_manager.reserve_quota(
            tenant_id="tenant_A", provider_id=pid, domain=domain, request_id="req_a3"
        )

        self.assertTrue(res_a1.allowed)
        self.assertTrue(res_a2.allowed)
        self.assertFalse(res_a3.allowed, "Tenant A concurrent cap reached (2)")

        # Tenant B quota is separate
        res_b1 = await self.quota_manager.reserve_quota(
            tenant_id="tenant_B", provider_id=pid, domain=domain, request_id="req_b1"
        )
        self.assertTrue(
            res_b1.allowed, "Tenant B quota reservation must succeed independently"
        )

        # Reconcile / release
        await self.quota_manager.reconcile_quota(
            tenant_id="tenant_A",
            provider_id=pid,
            domain=domain,
            request_id="req_a1",
            success=True,
        )
        res_a4 = await self.quota_manager.reserve_quota(
            tenant_id="tenant_A", provider_id=pid, domain=domain, request_id="req_a4"
        )
        self.assertTrue(res_a4.allowed, "Slot released after reconciliation")

    async def test_platform_safety_disable_prevents_all_calls_even_when_pinned(
        self,
    ) -> None:
        """Step 6 Acceptance: Disabling a provider prevents all calls even when named or pinned."""
        adapter = self.registry.register_fake(
            provider_id="pinned_disabled_prov", domain="weather"
        )

        # Enablement check before disable
        self.assertTrue(
            self.registry.is_enabled("weather", "pinned_disabled_prov", "tenant_a")
        )

        # Disable via feature flags mock
        with unittest.mock.patch(
            "services.common.providers.registry.get_settings"
        ) as mock_settings:
            mock_ff = unittest.mock.MagicMock()
            mock_ff.disabled_providers = ["pinned_disabled_prov"]
            mock_ff.disabled_agents = []
            mock_ff.enable_mcp_integrations = True
            mock_settings.return_value.feature_flags = mock_ff

            self.assertFalse(
                self.registry.is_enabled("weather", "pinned_disabled_prov", "tenant_a")
            )

            ctx = ProviderContext(
                tenant_id="tenant_a",
                policy_snapshot={
                    "pinned_provider_id": "pinned_disabled_prov",
                    "allow_pinning": True,
                },
            )
            eligible, diag = await self.selection_engine.resolve_eligible_adapters(
                registry=self.registry,
                domain="weather",
                operation="search",
                context=ctx,
            )

            self.assertEqual(
                len(eligible),
                0,
                "Disabled provider must not be selected even when explicitly pinned",
            )
            self.assertIn("pinned_disabled_prov", diag.excluded_providers)
            self.assertEqual(
                diag.excluded_providers["pinned_disabled_prov"],
                ExcludedReasonCode.DISABLED,
            )


if __name__ == "__main__":
    unittest.main()
