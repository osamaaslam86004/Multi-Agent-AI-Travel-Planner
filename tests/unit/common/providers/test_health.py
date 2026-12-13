"""
Unit tests for Provider Health Monitoring & Circuit Breaking (Section 13.3 - test_health.py).
"""

import unittest

from services.common.providers.health import ProviderHealthMonitor


class TestProviderHealth(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.monitor = ProviderHealthMonitor()

    def test_health_state_initial(self):
        snap = self.monitor.get_snapshot("test_prov")
        self.assertIsNone(snap)
