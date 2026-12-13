"""
End-to-End In-Process Workflow Integration Tests (Section 13.4 - test_phase5_full_workflow.py).
Exercises trip planning command flow from Draft -> Planning -> Completed state.
"""

import unittest

from services.synthesis_service.synthesizer import TravelSynthesizer


class TestPhase5FullWorkflowIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_full_trip_workflow_in_process(self):
        synth = TravelSynthesizer()
        results = {
            "user_query": "Tokyo 5 day trip",
            "flight": "SFO to NRT $850",
            "hotel": "Keio Plaza $200/night",
            "weather": "Clear skies",
            "destination": "Tokyo, Japan",
            "activities": "Shinjuku Gyoen, Shibuya Crossing",
            "transport": "N'EX Train",
            "requirements": "Visa-free entry 90 days",
        }
        synthesized = await synth.synthesize_trip(
            "trip_workflow_999", results, tenant_id="tenant_a"
        )
        self.assertEqual(synthesized.status, "COMPLETED")
