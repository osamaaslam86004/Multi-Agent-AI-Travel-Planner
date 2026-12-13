"""
Integration tests for Cancellation Fencing (Section 13.4 - test_phase5_cancellation.py).
"""

import unittest

from services.trip_store import recovery as trip_recovery


class TestPhase5CancellationIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_trip_fencing(self):
        fenced = await trip_recovery.check_cancellation_fence(
            "trip_cancelled_99", tenant_id="tenant_a"
        )
        self.assertFalse(fenced)
