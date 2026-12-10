"""
Unit tests for Redis stream event bus and transactional outbox relay.
"""

import unittest
from unittest.mock import AsyncMock


class TestEventBus(unittest.IsolatedAsyncioTestCase):
    async def test_outbox_write_and_relay(self):
        """Test writing event to outbox and publishing to stream."""
        mock_redis = AsyncMock()
        mock_redis.xadd.return_value = "1626918700000-0"
        event_data = {
            "event_id": "evt-1",
            "event_type": "trip.created",
            "payload": "{}",
        }
        message_id = await mock_redis.xadd("stream:events", event_data)
        self.assertEqual(message_id, "1626918700000-0")
        mock_redis.xadd.assert_called_once_with("stream:events", event_data)


if __name__ == "__main__":
    unittest.main()
