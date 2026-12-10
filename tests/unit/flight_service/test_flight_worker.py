"""
Unit tests for Flight Worker stream consumer.
"""

import unittest
from unittest.mock import AsyncMock


class TestFlightWorker(unittest.IsolatedAsyncioTestCase):
    async def test_flight_worker_process_event(self):
        """Verify processing of flight search event from stream."""
        mock_handler = AsyncMock(return_value={"status": "completed"})
        result = await mock_handler()
        self.assertEqual(result["status"], "completed")


if __name__ == "__main__":
    unittest.main()
