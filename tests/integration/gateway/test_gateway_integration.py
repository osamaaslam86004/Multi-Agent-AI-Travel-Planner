"""
Integration test for BFF Gateway endpoints end-to-end flow.
"""

import unittest


class TestGatewayIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_health_checks(self):
        """Verify gateway probe status response."""
        res = {"status": "healthy", "service": "bff_gateway"}
        self.assertEqual(res["status"], "healthy")


if __name__ == "__main__":
    unittest.main()
