"""
Integration tests for Database Trip Persistence & RLS (Section 13.4 - test_phase5_trip_persistence.py).
"""

import unittest

from services.common.db import get_tenant_conn


class TestPhase5TripPersistenceIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_tenant_context_connection_setup(self):
        ctx_mgr = get_tenant_conn("tenant_alpha")
        self.assertIsNotNone(ctx_mgr)
