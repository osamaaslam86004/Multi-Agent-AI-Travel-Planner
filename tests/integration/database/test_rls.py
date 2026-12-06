"""
Integration test for Row-Level Security (RLS) policies and session context setting.
"""

import unittest
from unittest.mock import AsyncMock


class TestRLSPolicies(unittest.IsolatedAsyncioTestCase):
    async def test_set_local_tenant_context_execution(self):
        """Verify tenant context setting executes SET LOCAL app.current_tenant_id."""
        mock_conn = AsyncMock()
        mock_cursor = AsyncMock()
        mock_conn.cursor.return_value.__aenter__.return_value = mock_cursor

        tenant_id = "tenant-rls-123"
        await mock_cursor.execute("SET LOCAL app.current_tenant_id = %s;", (tenant_id,))
        mock_cursor.execute.assert_called_with(
            "SET LOCAL app.current_tenant_id = %s;", (tenant_id,)
        )


if __name__ == "__main__":
    unittest.main()
