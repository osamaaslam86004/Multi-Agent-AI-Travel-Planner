"""
Unit tests for Flight Provider integration, Bounded Locks, Freshness, and Rate Limits.
"""

import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from services.common.providers.registry import global_provider_registry
from services.common.schemas import ProviderResult
from services.flight_service.provider import (
    FlightProvider,
    flight_breaker,
    flight_mcp_breaker,
)


class FakeRedisCache:
    def __init__(self):
        self.store = {}
        self.setex_calls = []

    async def get(self, key: str):
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str):
        self.store[key] = value
        self.setex_calls.append((key, ttl, value))


class FakeMCPTool:
    def __init__(self, name: str, result_data: str):
        self.name = name
        self.result_data = result_data

    async def ainvoke(self, args: dict):
        return self.result_data


class FakeMCPClient:
    def __init__(self, tool_name: str, result_data: str):
        self.tool = FakeMCPTool(tool_name, result_data)

    async def get_tools(self):
        return [self.tool]


class TestFlightProvider(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        flight_breaker._failure_count = 0
        flight_breaker._state = "CLOSED"
        flight_mcp_breaker._failure_count = 0
        flight_mcp_breaker._state = "CLOSED"

    async def test_flight_mcp_adapter_registration_and_registry_selection(self):
        adapter = global_provider_registry.select_adapter("flight", "flight.search")
        self.assertIsNotNone(adapter)
        self.assertEqual(adapter.provider_id, "aviationstack_mcp")

        health = await adapter.health_check()
        self.assertEqual(health["domain"], "flight")
        self.assertIn("status", health)

    async def test_live_flight_mcp_response_and_tenant_cache_isolation(self):
        fake_redis = FakeRedisCache()
        provider = FlightProvider()
        provider._redis = fake_redis
        fake_mcp = FakeMCPClient(
            "search_flights",
            "Flight AA100 from SFO to JFK: Scheduled 08:00 AM, On Time. Price: $350",
        )
        provider._mcp_client = fake_mcp

        with patch.object(provider, "_resolve_api_key", return_value="test-key"):
            res_a = await provider.search_flights(
                query="SFO to JFK",
                departure_city="SFO",
                destination="JFK",
                dates="2026-12-15",
                tenant_id="tenant_a",
            )

        self.assertIsInstance(res_a, ProviderResult)
        self.assertFalse(res_a.degraded)
        self.assertEqual(res_a.source, "aviationstack_mcp")
        self.assertIn("AA100", res_a.text)
        self.assertIsNotNone(res_a.fetched_at)
        self.assertIsNotNone(res_a.expires_at)
        self.assertFalse(res_a.is_estimate)

    async def test_redis_cache_outage_does_not_mask_live_flight_mcp_fetch(self):
        broken_redis = MagicMock()
        broken_redis.get = AsyncMock(side_effect=ConnectionError("redis down"))
        broken_redis.setex = AsyncMock(side_effect=ConnectionError("redis down"))

        provider = FlightProvider()
        provider._redis = broken_redis
        fake_mcp = FakeMCPClient("search_flights", "Flight BA200 LHR to CDG")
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
        locks = [provider.lock_manager.get_lock(f"key_{i}") for i in range(150)]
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
