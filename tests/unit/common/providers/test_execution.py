"""
Unit tests for Provider Execution Engine, Timeouts, and Retries (Section 13.3 - test_execution.py).
"""

import asyncio
import unittest

from services.common.providers.execution import ExecutionEngine
from services.common.providers.registry import ProviderRegistry


class TestExecutionEngine(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = ExecutionEngine()
        self.registry = ProviderRegistry()

    async def test_successful_execution(self):
        adapter = self.registry.register_fake(
            provider_id="exec_p1", domain="flight", mock_response_text="Success flight"
        )
        res = await adapter.execute("search")
        self.assertIn("Success flight", res.text)

    async def test_timeout_execution(self):
        adapter = self.registry.register_fake(
            provider_id="slow_p1", domain="flight", delay_seconds=0.1
        )
        # Execute with tiny timeout
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(adapter.execute("search"), timeout=0.01)

    async def test_fallback_receives_tenant_once_and_is_deadline_bounded(self):
        from services.common.providers.contracts import ProviderContext
        from services.common.providers.exceptions import ProviderExecutionError
        from services.common.schemas import ProviderResult

        self.registry.register_fake(
            provider_id="failing-provider",
            domain="flight",
            mock_error=RuntimeError("upstream unavailable"),
        )
        received = {}

        async def fallback(**kwargs):
            received.update(kwargs)
            return ProviderResult(text="estimated", source="fallback")

        result = await self.engine.execute_with_failover(
            registry=self.registry,
            domain="flight",
            operation="search",
            context=ProviderContext(tenant_id="tenant-safe"),
            fallback_func=fallback,
            max_retries_per_provider=0,
            tenant_id="tenant-safe",
        )
        self.assertTrue(result.degraded)
        self.assertTrue(result.is_estimate)
        self.assertEqual(received["tenant_id"], "tenant-safe")

        fallback_called = False

        async def slow_fallback(**kwargs):
            nonlocal fallback_called
            fallback_called = True
            await asyncio.sleep(0.2)
            return ProviderResult(text="late", source="fallback")

        with self.assertRaises(ProviderExecutionError):
            await self.engine.execute_with_failover(
                registry=ProviderRegistry(),
                domain="flight",
                operation="search",
                context=ProviderContext(tenant_id="tenant-safe", deadline_seconds=0.01),
                fallback_func=slow_fallback,
            )
        self.assertFalse(fallback_called)
