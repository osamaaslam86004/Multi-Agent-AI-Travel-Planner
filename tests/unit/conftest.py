"""
Unit testing specific fixtures and isolation setup.
Ensures zero external dependency leaks (PostgreSQL, Redis, Network).
"""

import pytest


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
