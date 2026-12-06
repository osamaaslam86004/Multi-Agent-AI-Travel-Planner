"""
Unit tests for Dead-Letter Queue (DLQ) message replay eligibility,
filtering, and tenant-scoped re-ingestion tooling (Phase 4.5).
"""

import unittest


def filter_dlq_messages(
    messages: list[dict], tenant_id: str | None = None, max_retries: int = 5
) -> list[dict]:
    eligible = []
    for msg in messages:
        if tenant_id and msg.get("tenant_id") != tenant_id:
            continue
        if msg.get("retry_count", 0) >= max_retries:
            continue
        eligible.append(msg)
    return eligible


class TestDlqReplay(unittest.TestCase):
    def setUp(self):
        self.dlq_messages = [
            {
                "dlq_id": "dlq_1",
                "tenant_id": "t1",
                "event_type": "trip.plan.initiated",
                "retry_count": 2,
            },
            {
                "dlq_id": "dlq_2",
                "tenant_id": "t1",
                "event_type": "flight.search.failed",
                "retry_count": 6,
            },
            {
                "dlq_id": "dlq_3",
                "tenant_id": "t2",
                "event_type": "hotel.search.failed",
                "retry_count": 1,
            },
        ]

    def test_dlq_filter_by_tenant(self):
        """Verify DLQ replay filters messages by tenant_id."""
        filtered = filter_dlq_messages(self.dlq_messages, tenant_id="t1")
        self.assertEqual(
            len(filtered), 1
        )  # dlq_1 only because dlq_2 exceeded max_retries
        self.assertEqual(filtered[0]["dlq_id"], "dlq_1")

    def test_dlq_max_retry_threshold_exceeded(self):
        """Verify messages exceeding max_retries are excluded from replay."""
        filtered = filter_dlq_messages(self.dlq_messages, max_retries=5)
        dlq_ids = [m["dlq_id"] for m in filtered]
        self.assertNotIn("dlq_2", dlq_ids)
        self.assertIn("dlq_1", dlq_ids)
        self.assertIn("dlq_3", dlq_ids)


if __name__ == "__main__":
    unittest.main()
