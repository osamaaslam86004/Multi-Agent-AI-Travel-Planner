"""
Unit testing specific fixtures and isolation setup.
Ensures zero external dependency leaks (PostgreSQL, Redis, Network).
"""

from typing import Any

import pytest

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    ProviderCapability,
    ProviderHealthState,
    ProviderMetadata,
    ProviderTier,
)


class FakeProviderAdapter(BaseProviderAdapter):
    """Configurable Fake Provider Adapter for unit testing platform selection, health, retries, and errors."""

    def __init__(
        self,
        provider_id: str = "fake_provider_1",
        domain: str = "flight",
        capabilities: list[str] | None = None,
        tier: ProviderTier = ProviderTier.PRIMARY,
        health_state: ProviderHealthState = ProviderHealthState.HEALTHY,
        response_payload: Any = None,
        raise_exception: Exception | None = None,
        latency_ms: float = 10.0,
        cost_per_req: float = 0.01,
    ):
        caps = [
            ProviderCapability(capability_id=c, domain=domain, description=f"Cap {c}")
            for c in (capabilities or [f"{domain}.search"])
        ]
        meta = ProviderMetadata(
            provider_id=provider_id,
            display_name=f"Fake {provider_id}",
            domain=domain,
            tier=tier,
            capabilities=caps,
            health_state=health_state,
        )
        super().__init__(metadata=meta)
        self.response_payload = response_payload or {
            "results": [f"{domain}_sample_item"]
        }
        self.raise_exception = raise_exception
        self.latency_ms = latency_ms
        self.cost_per_req = cost_per_req
        self.call_count = 0
        self.closed = False

    async def execute(self, capability: str, request_data: dict[str, Any]) -> Any:
        self.call_count += 1
        if self.raise_exception:
            raise self.raise_exception
        return self.response_payload

    async def check_health(self) -> ProviderHealthState:
        return self.metadata.health_state

    async def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def reset_environment_overrides(monkeypatch):
    """Ensure environment mutations don't leak between unit tests."""
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://user:pass@localhost:5432/travelbrain_test"
    )
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    yield


@pytest.fixture
def mock_tenant_context():
    return {
        "tenant_id": "tenant-test-123",
        "org_id": "org-test-456",
        "user_id": "user-test-789",
        "roles": ["traveler"],
    }


@pytest.fixture
def fake_provider_factory():
    def _create(**kwargs):
        return FakeProviderAdapter(**kwargs)

    return _create
