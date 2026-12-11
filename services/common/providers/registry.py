"""
Centralized Provider Registry, Capability Matrix, and Policy Enforcement (Step 1 & Step 2).
"""

import logging
import time
from typing import Any

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    ProviderContext,
)
from services.common.providers.exceptions import (
    ProviderCapabilityUnsupportedError,
    ProviderNotFoundError,
)
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.providers.registry")


class FakeProviderAdapter(BaseProviderAdapter):
    """Fake Provider Adapter for testing registry and execution without external dependencies (Step 2)."""

    def __init__(
        self,
        provider_id: str = "fake_provider",
        domain: str = "flight",
        provider_name: str = "Fake Test Provider",
        supported_capabilities: list[str] | None = None,
        mock_response_text: str = "Fake provider response OK",
    ):
        self._provider_id = provider_id
        self._domain = domain
        self._provider_name = provider_name
        self._capabilities_list = supported_capabilities or [f"{domain}.search"]
        self._mock_text = mock_response_text
        self._is_closed = False

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def provider_name(self) -> str:
        return self._provider_name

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
    ) -> ProviderResult:
        # Check capability support
        cap_id = f"{self._domain}.{operation}" if "." not in operation else operation
        if not self.supports_capability(cap_id):
            raise ProviderCapabilityUnsupportedError(
                message=f"Capability '{operation}' not supported by fake provider",
                provider_id=self._provider_id,
                domain=self._domain,
                capability=operation,
            )

        tenant = context.tenant_id if context else kwargs.get("tenant_id", "default")
        return ProviderResult(
            text=f"{self._mock_text} (tenant: {tenant})",
            source=self._provider_id,
            degraded=False,
            domain=self._domain,
            provider_id=self._provider_id,
            provider_name=self._provider_name,
            is_estimate=False,
        )

    async def close(self) -> None:
        self._is_closed = True


class ProviderRegistry:
    """Centralized Provider Registry and Capability Matrix Manager (Step 1 & Step 2)."""

    def __init__(self) -> None:
        self._adapters: dict[str, BaseProviderAdapter] = {}
        self._rate_counters: dict[str, list[float]] = {}

    def register(self, adapter: BaseProviderAdapter) -> None:
        key = f"{adapter.domain}:{adapter.provider_id}"
        self._adapters[key] = adapter
        logger.info(
            "Registered provider adapter '%s' for domain '%s' with capabilities %s",
            adapter.provider_id,
            adapter.domain,
            adapter.capabilities,
        )

    def register_fake(
        self,
        provider_id: str = "fake_provider",
        domain: str = "flight",
        capabilities: list[str] | None = None,
    ) -> FakeProviderAdapter:
        """Registers a fake provider adapter for isolated testing (Step 2 Acceptance)."""
        adapter = FakeProviderAdapter(
            provider_id=provider_id,
            domain=domain,
            supported_capabilities=capabilities,
        )
        self.register(adapter)
        return adapter

    def is_enabled(
        self, domain: str, provider_id: str, tenant_id: str = "default"
    ) -> bool:
        """Checks global and tenant feature flags for provider enablement (P5-B11)."""
        try:
            ff = get_settings().feature_flags
            if not ff.enable_mcp_integrations and "mcp" in provider_id.lower():
                return False
            if provider_id in ff.disabled_providers or domain in ff.disabled_agents:
                return False
        except Exception:  # noqa: BLE001
            logger.debug("Suppressed exception in feature flag check")
        return True

    def check_rate_limit(
        self, domain: str, provider_id: str, tenant_id: str = "default"
    ) -> tuple[bool, float]:
        """Enforces provider rate limits per minute atomically (P5-B10)."""
        key = f"{tenant_id}:{domain}:{provider_id}"
        now = time.time()
        window = 60.0
        rpm = 60
        try:
            rpm = get_settings().rate_limits.provider_default_rpm
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed fetching provider default rpm: %s", exc)

        timestamps = [t for t in self._rate_counters.get(key, []) if now - t < window]
        if len(timestamps) >= rpm:
            oldest = timestamps[0]
            retry_after = max(1.0, window - (now - oldest))
            return False, retry_after

        timestamps.append(now)
        self._rate_counters[key] = timestamps
        return True, 0.0

    def get_adapter(self, domain: str, provider_id: str) -> BaseProviderAdapter | None:
        key = f"{domain}:{provider_id}"
        return self._adapters.get(key)

    def select_adapter(
        self, domain: str, capability: str | None = None, tenant_id: str = "default"
    ) -> BaseProviderAdapter | None:
        """Selects an enabled, healthy adapter matching domain and capability (P5-B04, P5-B11)."""
        for adapter in self._adapters.values():
            if adapter.domain != domain:
                continue

            # Capability check
            if capability is not None and (
                not adapter.supports_capability(capability)
                and capability not in adapter.capabilities
            ):
                continue

            # Enablement check
            if not self.is_enabled(domain, adapter.provider_id, tenant_id):
                continue

            # Rate limit check
            allowed, _ = self.check_rate_limit(domain, adapter.provider_id, tenant_id)
            if allowed:
                return adapter

        return None

    def list_adapters(self, domain: str | None = None) -> list[BaseProviderAdapter]:
        if domain is None:
            return list(self._adapters.values())
        return [a for a in self._adapters.values() if a.domain == domain]

    def get_capability_matrix(
        self, domain: str | None = None
    ) -> dict[str, dict[str, CapabilityMetadata]]:
        """Returns provider inventory capability matrix (Step 1)."""
        matrix: dict[str, dict[str, CapabilityMetadata]] = {}
        for adapter in self.list_adapters(domain):
            matrix[adapter.provider_id] = adapter.get_capabilities()
        return matrix

    async def execute_operation(
        self,
        domain: str,
        operation: str,
        request: Any = None,
        context: ProviderContext | None = None,
        provider_id: str | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        """Standardized registry execution route with capability validation (Step 1 & Step 2)."""
        ctx = context or ProviderContext(tenant_id=kwargs.get("tenant_id", "default"))
        cap_id = f"{domain}.{operation}" if "." not in operation else operation

        adapter = None
        if provider_id:
            adapter = self.get_adapter(domain, provider_id)
        else:
            adapter = self.select_adapter(domain, cap_id, ctx.tenant_id)

        if not adapter:
            raise ProviderNotFoundError(
                message=f"No active provider adapter found for domain '{domain}' and capability '{cap_id}'",
                domain=domain,
            )

        # Pre-execution capability check
        if not adapter.supports_capability(cap_id) and not adapter.supports_capability(
            f"{domain}.search"
        ):
            raise ProviderCapabilityUnsupportedError(
                message=f"Provider '{adapter.provider_id}' does not support operation '{cap_id}'",
                provider_id=adapter.provider_id,
                domain=domain,
                capability=cap_id,
            )

        return await adapter.execute(
            operation=operation,
            request=request,
            context=ctx,
            **kwargs,
        )


global_provider_registry = ProviderRegistry()
