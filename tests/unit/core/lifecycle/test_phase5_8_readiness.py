"""
Unit tests for Phase 5.8 — API, configuration, observability, and operational readiness.
"""

import unittest

from services.common.telemetry import (
    record_cache_operation,
    record_provider_metrics,
    record_rate_limit_rejection,
    update_breaker_metric,
)
from services.core.config.mcp import MCPSettings, ProviderDomainConfig
from services.core.config.rate_limits import RateLimitSettings
from services.shared.dependencies import get_settings_dep


class TestPhase58OperationalReadiness(unittest.TestCase):
    def test_mcp_settings_and_bounds_validation(self):
        mcp = MCPSettings()
        self.assertTrue(mcp.fake_provider_fallback_enabled)
        self.assertGreaterEqual(mcp.mcp_timeout_seconds, 1.0)
        self.assertLessEqual(mcp.mcp_max_retries, 5)

    def test_provider_domain_config_bounds(self):
        cfg = ProviderDomainConfig(
            enabled=True,
            priority=5,
            timeout_seconds=10.0,
            max_retries=2,
            cache_ttl_seconds=1800,
            cost_per_request_usd=0.01,
        )
        self.assertEqual(cfg.priority, 5)
        self.assertEqual(cfg.timeout_seconds, 10.0)
        self.assertEqual(cfg.cost_per_request_usd, 0.01)

    def test_rate_limit_settings_bounds(self):
        rl = RateLimitSettings()
        self.assertGreaterEqual(rl.global_rate_limit_per_minute, 1)
        self.assertGreaterEqual(rl.provider_default_rpm, 1)
        self.assertGreaterEqual(rl.max_concurrent_provider_requests, 1)

    def test_dependency_injection_settings(self):
        settings = get_settings_dep()
        self.assertIsNotNone(settings)
        self.assertIsNotNone(settings.app)

    def test_telemetry_metrics_recording_does_not_raise(self):
        # Verify recording telemetry metrics does not raise errors even when called repeatedly
        record_provider_metrics(
            provider="test_prov",
            domain="flight",
            operation="search",
            outcome="success",
            latency_seconds=0.15,
            cost_dollars=0.002,
            tenant_tier="standard",
        )
        record_cache_operation(domain="hotel", result="hit")
        record_rate_limit_rejection(domain="transport", tenant_tier="tier1")
        update_breaker_metric(provider_name="test_prov", state_str="CLOSED")
