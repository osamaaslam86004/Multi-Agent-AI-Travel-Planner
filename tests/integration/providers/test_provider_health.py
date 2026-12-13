"""
Integration tests for Provider Health Probes and Credentials (Section 13.4 - test_provider_health.py).
"""

import unittest

from services.common.providers.health import global_health_monitor


class TestProviderHealthIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_health_monitor_integration(self):
        global_health_monitor.record_success("flight", "mcp_p1")
        state = global_health_monitor.get_health_state("flight", "mcp_p1")
        self.assertEqual(state.value.upper(), "HEALTHY")
