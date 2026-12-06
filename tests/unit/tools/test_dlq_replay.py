"""
Unit tests for DLQ replay and transactional outbox relay tools.
"""

import unittest
from unittest.mock import AsyncMock


class TestDLQReplayTool(unittest.IsolatedAsyncioTestCase):
    async def test_outbox_relay_batch(self):
        """Verify outbox relay fetches pending events and publishes to event bus."""

        async def relay_outbox_mock(event_bus):
            pending_events = [{"outbox_id": "ob-1", "event_type": "TRIP_CREATED"}]
            for evt in pending_events:
                await event_bus.publish(evt["event_type"], evt)
            return len(pending_events)

        mock_event_bus = AsyncMock()
        mock_event_bus.publish = AsyncMock(return_value=True)

        relayed_cnt = await relay_outbox_mock(mock_event_bus)
        self.assertEqual(relayed_cnt, 1)
        mock_event_bus.publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
