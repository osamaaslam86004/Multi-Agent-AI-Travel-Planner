"""
Integration tests for 7-Domain Synthesis and Conflict Surface (Section 13.4 - test_phase5_synthesis.py).
"""

import unittest

from services.synthesis_service.synthesizer import TravelSynthesizer


class TestPhase5SynthesisIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_full_7_domain_synthesis(self):
        synth = TravelSynthesizer()
        results = {
            "flight": {"origin": "SFO", "destination": "CDG"},
            "hotel": {"property_name": "Hotel de Ville"},
            "weather": {"forecast": "Sunny 22C"},
            "destination": {"attractions": ["Eiffel Tower"]},
            "activities": {"activities": ["Louvre Tour"]},
            "transport": {"mode": "Metro"},
            "requirements": {"visa": "ETIAS required"},
        }
        res = await synth.synthesize_trip(
            "trip_synth_777", results, tenant_id="tenant_a"
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.status, "COMPLETED")
