"""
Unit testing specific fixtures and isolation setup.
Ensures zero external dependency leaks (PostgreSQL, Redis, Network).
"""

from typing import Any
from unittest.mock import AsyncMock

import pytest

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    ProviderCapability,
    ProviderContext,
    ProviderHealthState,
    ProviderMetadata,
    ProviderTier,
)
from services.common.providers.testing import reset_provider_runtime_state
from services.common.schemas import ProviderResult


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
        self._provider_id = provider_id
        self._domain = domain
        self._tier = tier
        self._health_state = health_state
        self._capabilities_list = capabilities or [f"{domain}.search"]
        caps = [
            ProviderCapability(capability_id=c, domain=domain, description=f"Cap {c}")
            for c in self._capabilities_list
        ]
        self.metadata = ProviderMetadata(
            provider_id=provider_id,
            display_name=f"Fake {provider_id}",
            domain=domain,
            tier=tier,
            capabilities=caps,
            health_state=health_state,
        )
        self.response_payload = response_payload or {
            "results": [f"{domain}_sample_item"]
        }
        self.raise_exception = raise_exception
        self.latency_ms = latency_ms
        self.cost_per_req = cost_per_req
        self.call_count = 0
        self.closed = False

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def provider_name(self) -> str:
        return f"Fake {self._provider_id}"

    @property
    def domain(self) -> str:
        return self._domain

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        res = {}
        for cap in self._capabilities_list:
            res[cap] = CapabilityMetadata(
                capability_id=cap,
                domain=self._domain,
                description=f"Mock capability {cap}",
                status=CapabilityStatus.SUPPORTED,
            )
        return res

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=self._provider_id,
            is_valid=True,
            message="Fake credentials valid",
        )

    async def execute(
        self,
        operation: str = "search",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> Any:
        self.call_count += 1
        if self.raise_exception:
            raise self.raise_exception
        return ProviderResult(
            text=str(self.response_payload),
            source=self._provider_id,
            degraded=False,
            domain=self._domain,
            provider_id=self._provider_id,
            provider_name=f"Fake {self._provider_id}",
        )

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


@pytest.fixture(autouse=True)
def mock_db_pool_for_unit_tests(monkeypatch):
    """Ensure unit tests run with in-memory persistence fallback without real PostgreSQL connection attempts."""
    import services.common.db as db_module

    monkeypatch.setattr(db_module, "init_db_pool", AsyncMock(return_value=None))
    monkeypatch.setattr(db_module, "_write_pool", None)
    monkeypatch.setattr(db_module, "_read_pool", None)
    monkeypatch.setattr(db_module, "_pool", None)
    yield


@pytest.fixture(autouse=True)
def reset_provider_global_state():
    """Isolate tests from process-wide provider state (circuit breakers, rate windows, tenant policies)."""
    reset_provider_runtime_state()
    yield
    reset_provider_runtime_state()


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
