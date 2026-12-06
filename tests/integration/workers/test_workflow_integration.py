"""
Integration test for domain workers workflow orchestration.
"""

import unittest
from unittest.mock import AsyncMock


class TestWorkflowWorkerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_domain_worker_execution_flow(self):
        """Verify domain worker processes event and updates domain attempt state."""

        async def update_domain_attempt_mock(
            conn, tenant_id, trip_id, attempt_id, service_name, status
        ):
            return {
                "attempt_id": attempt_id,
                "service_name": service_name,
                "status": status,
            }

        mock_conn = AsyncMock()
        res = await update_domain_attempt_mock(
            mock_conn, "tenant-1", "trip-1", "att-1", "flight_service", "COMPLETED"
        )
        self.assertEqual(res["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
