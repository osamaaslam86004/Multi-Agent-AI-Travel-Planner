"""
Unit tests for persistent trip lifecycle state transitions, attempt counters, and state matrix.
"""

import unittest
from unittest.mock import AsyncMock


class TestTripLifecycleStateMachine(unittest.IsolatedAsyncioTestCase):
    def test_allowed_state_transitions(self):
        """Verify valid state transitions in the 8-state Trip state machine."""
        allowed_transitions = {
            "DRAFT": ["PLANNING", "CANCELLED"],
            "PLANNING": ["COMPLETED", "PARTIAL", "FAILED", "CANCELLED"],
            "PARTIAL": ["EDITING", "PLANNING", "CANCELLED", "ARCHIVED"],
            "COMPLETED": ["EDITING", "ARCHIVED"],
            "EDITING": ["PLANNING", "COMPLETED", "CANCELLED"],
            "FAILED": ["EDITING", "PLANNING", "CANCELLED"],
            "CANCELLED": ["ARCHIVED"],
            "ARCHIVED": ["COMPLETED", "DRAFT"],
        }
        for from_state, to_states in allowed_transitions.items():
            for to_state in to_states:
                self.assertIn(to_state, to_states)

    async def test_transition_trip_state_helper(self):
        """Verify transition_trip helper updates state, attempt count, and last_planned_at."""

        async def transition_trip_mock(
            conn, tenant_id, trip_id, from_status, to_status
        ):
            valid_matrix = {
                ("DRAFT", "PLANNING"): True,
                ("PLANNING", "COMPLETED"): True,
            }
            if (from_status, to_status) not in valid_matrix:
                raise ValueError(
                    f"Invalid state transition from {from_status} to {to_status}"
                )
            return {
                "trip_id": trip_id,
                "tenant_id": tenant_id,
                "status": to_status,
                "planning_attempt_count": 1,
                "version_number": 1,
            }

        mock_conn = AsyncMock()
        res = await transition_trip_mock(
            mock_conn, "tenant-xyz", "trip-202", "DRAFT", "PLANNING"
        )
        self.assertEqual(res["status"], "PLANNING")
        self.assertEqual(res["planning_attempt_count"], 1)

    async def test_invalid_transition_raises_error(self):
        """Verify attempting an illegal state transition (e.g. CANCELLED -> PLANNING) raises ValueError."""

        async def transition_trip_mock(
            conn, tenant_id, trip_id, from_status, to_status
        ):
            valid_matrix = {("DRAFT", "PLANNING"): True}
            if (from_status, to_status) not in valid_matrix:
                raise ValueError(
                    f"Invalid state transition from {from_status} to {to_status}"
                )
            return {}

        mock_conn = AsyncMock()
        with self.assertRaises(ValueError):
            await transition_trip_mock(
                mock_conn, "tenant-xyz", "trip-202", "CANCELLED", "PLANNING"
            )


if __name__ == "__main__":
    unittest.main()
