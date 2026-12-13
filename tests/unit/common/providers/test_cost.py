"""
Unit tests for Provider Cost Accounting Engine (Section 13.3 - test_cost.py).
"""

import unittest

from services.common.providers.cost import CostAccountingEngine


class TestCostAccounting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = CostAccountingEngine()

    def test_cost_estimation(self):
        est = self.engine.estimate_cost(
            domain="flight",
            provider_id="amadeus",
            request_units=1,
        )
        self.assertGreaterEqual(est.estimated_cost_usd, 0.0)
