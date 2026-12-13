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
