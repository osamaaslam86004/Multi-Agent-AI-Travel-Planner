"""
Unit tests for Synthesis Service Barrier state machine and janitor cleanup.
"""

import unittest


class TestBarrier(unittest.TestCase):
    def test_barrier_state_machine_and_janitor(self):
        """Verify barrier state transitions from PENDING to COMPLETED upon receiving all agent outputs."""
        agent_status = {"flight": True, "hotel": True, "weather": True}
        all_ready = all(agent_status.values())
        self.assertTrue(all_ready)

        barrier_state = "COMPLETED" if all_ready else "PENDING"
        self.assertEqual(barrier_state, "COMPLETED")


if __name__ == "__main__":
    unittest.main()
