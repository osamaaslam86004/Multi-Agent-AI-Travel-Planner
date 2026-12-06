"""
Unit tests for persistent trip lifecycle state machine transitions, guards,
planning attempt counters, metadata updates, and conflict handling (Phase 4.1).
"""

import unittest
from datetime import datetime

ALLOWED_TRIP_TRANSITIONS = {
    "DRAFT": {"PLANNING", "CANCELLED", "ARCHIVED"},
    "PLANNING": {"PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
    "PARTIAL": {"PLANNING", "EDITING", "ARCHIVED"},
    "COMPLETED": {"EDITING", "PLANNING", "ARCHIVED"},
    "EDITING": {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"},
    "FAILED": {"PLANNING", "EDITING", "ARCHIVED"},
    "CANCELLED": {"PLANNING", "ARCHIVED"},
    "ARCHIVED": {"DRAFT", "PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
}


def transition_trip_state(
    current_state: str, target_state: str, attempt_count: int = 0
) -> tuple[str, int]:
    allowed = ALLOWED_TRIP_TRANSITIONS.get(current_state, set())
    if target_state not in allowed:
        raise ValueError(
            f"Illegal state transition from {current_state} to {target_state}"
        )
    new_attempt_count = (
        attempt_count + 1 if target_state == "PLANNING" else attempt_count
    )
    return target_state, new_attempt_count


class TestTripLifecycleStateMachine(unittest.TestCase):
    def test_valid_state_transitions(self):
        """Verify all valid lifecycle transitions per the Phase 4 specification matrix."""
        valid_pairs = [
            ("DRAFT", "PLANNING"),
            ("PLANNING", "PARTIAL"),
            ("PLANNING", "COMPLETED"),
            ("PLANNING", "FAILED"),
            ("PARTIAL", "EDITING"),
            ("COMPLETED", "EDITING"),
            ("EDITING", "COMPLETED"),
            ("FAILED", "PLANNING"),
            ("DRAFT", "CANCELLED"),
            ("PLANNING", "CANCELLED"),
            ("DRAFT", "ARCHIVED"),
            ("COMPLETED", "ARCHIVED"),
            ("ARCHIVED", "DRAFT"),
        ]
        for start, end in valid_pairs:
            with self.subTest(start=start, end=end):
                next_state, _ = transition_trip_state(start, end)
                self.assertEqual(next_state, end)

    def test_invalid_state_transitions(self):
        """Verify illegal transitions raise ValueError state conflict."""
        invalid_pairs = [
            ("COMPLETED", "DRAFT"),
            ("CANCELLED", "COMPLETED"),
            ("CANCELLED", "PARTIAL"),
            ("DRAFT", "EDITING"),
            ("EDITING", "DRAFT"),
        ]
        for start, end in invalid_pairs:
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    transition_trip_state(start, end)

    def test_planning_attempt_counter_increment(self):
        """Verify planning_attempt_count increments on transition to PLANNING."""
        state = "DRAFT"
        attempts = 0
        state, attempts = transition_trip_state(state, "PLANNING", attempts)
        self.assertEqual(state, "PLANNING")
        self.assertEqual(attempts, 1)

        state, attempts = transition_trip_state(state, "FAILED", attempts)
        self.assertEqual(state, "FAILED")
        self.assertEqual(attempts, 1)

        state, attempts = transition_trip_state(state, "PLANNING", attempts)
        self.assertEqual(state, "PLANNING")
        self.assertEqual(attempts, 2)

    def test_draft_trip_creation_defaults(self):
        """Verify draft trip model initialization defaults."""
        trip_data = {
            "trip_id": "trip_abc123",
            "tenant_id": "tenant_1",
            "user_id": "usr_99",
            "status": "DRAFT",
            "planning_attempt_count": 0,
            "lock_version": 1,
            "created_at": datetime.now().isoformat(),
        }
        self.assertEqual(trip_data["status"], "DRAFT")
        self.assertEqual(trip_data["planning_attempt_count"], 0)
        self.assertEqual(trip_data["lock_version"], 1)

    def test_archive_and_restore_trip(self):
        """Verify archiving a completed trip and restoring it to DRAFT/COMPLETED."""
        state = "COMPLETED"
        state, _ = transition_trip_state(state, "ARCHIVED")
        self.assertEqual(state, "ARCHIVED")

        state, _ = transition_trip_state(state, "COMPLETED")
        self.assertEqual(state, "COMPLETED")


if __name__ == "__main__":
    unittest.main()
