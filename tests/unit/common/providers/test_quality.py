"""
Unit tests for Provider Quality Scoring Engine (Section 13.3 - test_quality.py).
"""

import unittest

from services.common.providers.quality import ProviderQualityEvaluator
from services.common.schemas import ProviderResult


class TestQualityScorer(unittest.IsolatedAsyncioTestCase):
    def test_score_calculation(self):
        res = ProviderResult(
            provider_id="amadeus",
            domain="flight",
            text="Flight result valid",
            degraded=False,
        )
        eval_res = ProviderQualityEvaluator.evaluate(res, domain="flight")
        self.assertGreaterEqual(eval_res.overall_score, 0.0)
        self.assertLessEqual(eval_res.overall_score, 1.0)
