"""
Unit tests for Provider Interface Base Class (Section 13.3 - test_base.py).
"""

import unittest
from typing import Any

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    HealthState,
    ProviderContext,
)
from services.common.schemas import ProviderResult


class DummyTestAdapter(BaseProviderAdapter):
    def __init__(self, pid: str = "dummy_adapter"):
        self._pid = pid
        self.close_count = 0

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def provider_name(self) -> str:
        return "Dummy Adapter"

    @property
    def domain(self) -> str:
        return "flight"

    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        return {
            "flight.search": CapabilityMetadata(
                capability_id="flight.search",
                domain="flight",
                description="Search flights capability",
                status=CapabilityStatus.SUPPORTED,
            )
        }

    async def validate_credentials(self) -> CredentialValidationResult:
        return CredentialValidationResult(
            provider_id=self.provider_id,
            status=CredentialStatus.VALID,
            is_valid=True,
            message="Valid test credentials",
        )

    async def execute(
        self,
        operation: str = "search",
        request: Any = None,
        context: ProviderContext | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        if not self.supports_capability(operation):
            raise ValueError(f"Unsupported operation: {operation}")
        return ProviderResult(
            provider=self.provider_id,
            domain=self.domain,
            status="SUCCESS",
            results="dummy_result",
        )

    async def close(self) -> None:
        self.close_count += 1


class TestBaseProviderAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_and_capabilities(self):
        adapter = DummyTestAdapter()
        self.assertEqual(adapter.provider_id, "dummy_adapter")
        self.assertEqual(adapter.domain, "flight")
        self.assertTrue(adapter.supports_capability("flight.search"))
        self.assertFalse(adapter.supports_capability("flight.booking"))

    async def test_unsupported_operation_rejection(self):
        adapter = DummyTestAdapter()
        with self.assertRaises(ValueError):
            await adapter.execute("flight.booking")

    async def test_health_check_execution(self):
        adapter = DummyTestAdapter()
        health = await adapter.health_check()
        self.assertEqual(health.status, HealthState.HEALTHY)
        self.assertEqual(health.provider_id, "dummy_adapter")

    async def test_close_called_once(self):
        adapter = DummyTestAdapter()
        await adapter.close()
        self.assertEqual(adapter.close_count, 1)
