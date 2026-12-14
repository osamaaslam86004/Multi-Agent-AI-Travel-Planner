"""
Root pytest configuration and non-HA test fixtures for TravelBrain AI (Phase 5 Section 13).
Provides isolated fixtures, fake providers, mock transports, fake clocks, and test data factories.
"""

import os
import time
from typing import Any

import pytest

os.environ.setdefault("APP_ENVIRONMENT", "testing")
os.environ.setdefault("APP_ENV", "testing")


@pytest.fixture(scope="session", autouse=True)
def is_test_environment():
    os.environ["APP_ENVIRONMENT"] = "testing"
    os.environ["APP_ENV"] = "testing"
    return True


class FakeClock:
    """Deterministic fake clock for testing timeouts, deadlines, and cache TTL decay."""

    def __init__(self, initial_time: float = 1700000000.0):
        self._current_time = initial_time

    def now(self) -> float:
        return self._current_time

    def advance(self, seconds: float):
        self._current_time += seconds

    async def sleep(self, seconds: float):
        self._current_time += seconds


class FakeHTTPTransport:
    """Fake HTTP transport / mock server for REST adapter testing."""

    def __init__(self, responses: dict[str, Any] | None = None):
        self.responses = responses or {}
        self.requests_made: list[dict[str, Any]] = []

    def register_response(
        self, url_pattern: str, status_code: int = 200, json_body: Any = None
    ):
        self.responses[url_pattern] = {
            "status_code": status_code,
            "body": json_body or {},
        }

    async def handle_request(
        self, method: str, url: str, headers: dict | None = None, json: Any = None
    ):
        self.requests_made.append(
            {"method": method, "url": url, "headers": headers, "json": json}
        )
        for pattern, resp in self.responses.items():
            if pattern in url:
                return resp["status_code"], resp["body"]
        return 200, {"status": "ok"}


class FakeMCPClient:
    """Fake MCP Client and tool execution registry for testing MCP server integrations."""

    def __init__(self):
        self.tools: dict[str, Any] = {}
        self.call_history: list[dict[str, Any]] = []

    def register_tool(self, name: str, output: Any, schema: dict | None = None):
        self.tools[name] = {"output": output, "schema": schema or {}}

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.call_history.append({"tool": name, "arguments": arguments})
        if name in self.tools:
            res = self.tools[name]["output"]
            if isinstance(res, Exception):
                raise res
            return res
        return {"result": f"mock_result_for_{name}"}


class FakeRedisClient:
    """In-memory Redis fake with TTL, token bucket, key isolation, and basic get/setex/delete."""

    def __init__(self):
        self._store: dict[str, Any] = {}
        self._expirations: dict[str, float] = {}

    async def get(self, key: str) -> str | None:
        if key in self._expirations and time.time() > self._expirations[key]:
            del self._store[key]
            del self._expirations[key]
            return None
        return self._store.get(key)

    async def setex(self, key: str, ttl_seconds: int, value: str):
        self._store[key] = value
        self._expirations[key] = time.time() + ttl_seconds

    async def delete(self, key: str):
        self._store.pop(key, None)
        self._expirations.pop(key, None)

    async def eval(self, script: str, numkeys: int, *keys_and_args):
        # Basic mock for token bucket or barrier Lua scripts
        return 1


@pytest.fixture
def fake_clock():
    return FakeClock()


@pytest.fixture
def fake_mcp_client():
    return FakeMCPClient()


@pytest.fixture
def fake_redis():
    return FakeRedisClient()


@pytest.fixture
def tenant_a_context():
    return {
        "tenant_id": "tenant-alpha",
        "org_id": "org-alpha-100",
        "user_id": "user-alpha-001",
        "roles": ["traveler", "planner"],
    }


@pytest.fixture
def tenant_b_context():
    return {
        "tenant_id": "tenant-beta",
        "org_id": "org-beta-200",
        "user_id": "user-beta-002",
        "roles": ["traveler"],
    }
