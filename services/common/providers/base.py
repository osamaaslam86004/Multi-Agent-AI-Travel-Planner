"""
Standardized Abstract Provider Adapter Base Class (Step 2).
"""

import time
from abc import ABC, abstractmethod
from typing import Any

from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialValidationResult,
    HealthProbeResult,
    HealthState,
)
from services.common.schemas import ProviderResult


class BaseProviderAdapter(ABC):
    """Abstract Base Class for all Domain Provider Adapters (Step 2)."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Unique ID for this adapter (e.g. 'aviationstack_mcp')."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Human-readable provider name (e.g. 'AviationStack MCP Provider')."""

    @property
    @abstractmethod
    def domain(self) -> str:
        """Domain governed by this adapter (e.g. 'flight', 'hotel', 'weather')."""

    @property
    def adapter_version(self) -> str:
        """Version of this adapter implementation."""
        return "1.0.0"

    @property
    def priority(self) -> float:
        """Default provider priority; tenant policy may override this value."""
        return 100.0

    @abstractmethod
    def get_capabilities(self) -> dict[str, CapabilityMetadata]:
        """Returns map of capability_id -> CapabilityMetadata for this adapter (Step 1)."""

    @property
    def capabilities(self) -> list[str]:
        """Legacy capability strings property for backward compatibility."""
        return [
            cid
            for cid, meta in self.get_capabilities().items()
            if meta.status in (CapabilityStatus.SUPPORTED, CapabilityStatus.PARTIAL)
        ]

    def supports_capability(self, capability_id: str) -> bool:
        """Check if adapter explicitly supports a capability (Step 1)."""
        caps = self.get_capabilities()
        if capability_id not in caps:
            return False
        st = caps[capability_id].status
        return st in (CapabilityStatus.SUPPORTED, CapabilityStatus.PARTIAL)

    @abstractmethod
    async def validate_credentials(self) -> CredentialValidationResult:
        """Validate API keys or tokens without exposing secrets (Step 2)."""

    async def health_check(self) -> HealthProbeResult:
        """Health probe returning HealthState and latency (Step 2)."""
        start_t = time.perf_counter()
        cred = await self.validate_credentials()
        latency = (time.perf_counter() - start_t) * 1000.0
        st = HealthState.HEALTHY if cred.is_valid else HealthState.UNHEALTHY
        code = "OK" if cred.is_valid else "CREDENTIALS_INVALID"
        return HealthProbeResult(
            provider_id=self.provider_id,
            domain=self.domain,
            status=st,
            latency_ms=round(latency, 2),
            diagnostic_code=code,
            capabilities=self.capabilities,
        )

    @abstractmethod
    async def execute(
        self,
        operation: str = "search",
        request: Any = None,
        context: Any = None,
        **kwargs: Any,
    ) -> ProviderResult:
        """Executes domain lookup and returns a standardized ProviderResult (Step 2)."""

    async def close(self) -> None:
        """Deterministic lifecycle teardown (Step 2)."""
