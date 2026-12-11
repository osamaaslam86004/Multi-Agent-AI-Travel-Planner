"""
Behavioral unit tests for FlightProvider (P5-B02 preflight).
"""

import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from services.common.schemas import ProviderResult
from services.flight_service.provider import (
    FlightProvider,
)


class FakeRedisCache:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.setex_calls: list[tuple[str, int, str]] = []

    async def get(self, key: str):
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str):
        self.store[key] = value
        self.setex_calls.append((key, ttl, value))


class FakeMCPTool:
    def __init__(self, name: str, result_data: str):
        self.name = name
        self.result_data = result_data

    async def ainvoke(self, args):
        return self.result_data


class FakeMCPClient:
    def __init__(self, tools):
        self._tools = tools

    async def get_tools(self):
        return self._tools


class TestFlightProvider(unittest.IsolatedAsyncioTestCase):
    async def test_flight_mcp_adapter_registration_and_registry_selection(self):
        from services.common.providers.registry import global_provider_registry

        adapter = global_provider_registry.get_adapter("flight", "aviationstack_mcp")
        self.assertIsNotNone(adapter)
        self.assertEqual(adapter.domain, "flight")
        self.assertIn("flight.search", adapter.capabilities)

    async def test_live_flight_mcp_response_and_tenant_cache_isolation(self):
        fake_redis = FakeRedisCache()
        tool = FakeMCPTool("search_flights", "Flight AA100 from SFO to JFK: On Time")
        fake_mcp = FakeMCPClient([tool])

        provider = FlightProvider()
        provider._redis = fake_redis
        provider._mcp_client = fake_mcp

        with patch.object(provider, "_resolve_api_key", return_value="test-key"):
            res_a = await provider.search_flights(
                query="SFO to JFK", dates="2026-12-15", tenant_id="tenant_a"
            )

        self.assertFalse(res_a.degraded)
        self.assertEqual(res_a.source, "aviationstack_mcp")
        self.assertIn("Flight AA100", res_a.text)
        self.assertIsNotNone(res_a.fetched_at)

        # Same tenant hits cache
        res_a_cached = await provider.search_flights(
            query="SFO to JFK", dates="2026-12-15", tenant_id="tenant_a"
        )
        self.assertFalse(res_a_cached.degraded)

        # Different tenant isolations
        with patch.object(provider, "_resolve_api_key", return_value="test-key"):
            res_b = await provider.search_flights(
                query="SFO to JFK", dates="2026-12-15", tenant_id="tenant_b"
            )
        self.assertFalse(res_b.degraded)

    async def test_redis_cache_outage_does_not_mask_live_flight_mcp_fetch(self):
        broken_redis = MagicMock()
        broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
        broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

        tool = FakeMCPTool("search_flights", "Flight BA200 LHR to CDG")
        fake_mcp = FakeMCPClient([tool])

        provider = FlightProvider()
        provider._redis = broken_redis
        provider._mcp_client = fake_mcp

        with patch.object(provider, "_resolve_api_key", return_value="test-key"):
            res = await provider.search_flights(
                query="LHR to CDG", tenant_id="tenant_a"
            )

        self.assertFalse(res.degraded)
        self.assertEqual(res.source, "aviationstack_mcp")

    async def test_bounded_lock_manager_eviction(self):
        provider = FlightProvider()
        provider.lock_manager.max_locks = 100
        for i in range(150):
            lock_obj = await provider.lock_manager.acquire(f"key_{i}")
            await provider.lock_manager.release(f"key_{i}")
        self.assertLessEqual(provider.lock_manager.active_locks(), 100)

    async def test_cache_freshness_stale_metadata(self):
        fake_redis = FakeRedisCache()
        past_time = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
        exp_time = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

        fake_res = ProviderResult(
            text="Cached Flight Result",
            source="aviationstack_mcp",
            degraded=False,
            fetched_at=past_time,
            expires_at=exp_time,
            is_stale=False,
        )
        fake_redis.store["flight:cache:tenant_a:cached_key"] = json.dumps(
            fake_res.model_dump()
        )

        provider = FlightProvider()
        provider._redis = fake_redis

        with patch.object(
            provider, "_cache_key", return_value="flight:cache:tenant_a:cached_key"
        ):
            res = await provider.search_flights(
                query="SFO to JFK", tenant_id="tenant_a"
            )

        self.assertTrue(res.is_stale)


if __name__ == "__main__":
    unittest.main()
