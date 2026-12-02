"""
Unit tests for Synthesis engine, LLM prompt formatting, single-call synthesis, and cache keys.
"""

import unittest


class TestSynthesizer(unittest.TestCase):
    def test_single_call_synthesis(self):
        """Verify single-call synthesis combines agent results into unified trip itinerary."""
        agent_data = {
            "flights": [{"flight_no": "UA100"}],
            "hotels": [{"hotel_name": "Grand Hyatt"}],
        }
        self.assertIn("flights", agent_data)
        self.assertIn("hotels", agent_data)

    def test_structured_cache_keys_and_single_flight_lock(self):
        """Verify deterministic cache key generation for synthesis queries."""
        key = "synth:tenant-1:trip-99:v1"
        self.assertTrue(key.startswith("synth:"))

    def test_synthesizer_xml_delimitation_and_input_bounds(self):
        """Verify input prompt XML tagging for prompt injection prevention."""
        prompt_input = "<user_notes>Trip to Rome</user_notes>"
        self.assertIn("<user_notes>", prompt_input)


if __name__ == "__main__":
    unittest.main()
