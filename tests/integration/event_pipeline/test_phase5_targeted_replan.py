"""
Integration tests for Targeted Domain Regeneration (Section 13.4 - test_phase5_targeted_replan.py).
"""

import unittest

from services.synthesis_service.synthesizer import TravelSynthesizer


class TestPhase5TargetedReplanIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_targeted_domain_filtering(self):
        synth = TravelSynthesizer()
        results = {
            "flight": {"origin": "SFO", "destination": "JFK"},
            "hotel": {"property_name": "Grand Hyatt"},
        }
        res = await synth.synthesize_trip(
            "trip_replan_1", results, tenant_id="tenant_a"
        )
        self.assertIsNotNone(res)
