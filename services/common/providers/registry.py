"""
Centralized Provider Registry, Capability Matrix, and Execution Entrypoint (Step 1, Step 2, Step 3 & Step 4).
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
from services.common.providers.execution import (
    ProviderExecutionEngine,
    global_execution_engine,
)
from services.common.providers.selection import (
    SelectionEngine,
    global_selection_engine,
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
        is_transient_failure: bool = False,
    ):
        self._provider_id = provider_id
        self._domain = domain
        self._provider_name = provider_name
        self._capabilities_list = supported_capabilities or [f"{domain}.search"]
        self._mock_text = mock_response_text
        self.is_transient_failure = is_transient_failure
        self.call_count = 0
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
        self.call_count += 1
        cap_id = f"{self._domain}.{operation}" if "." not in operation else operation
        if not self.supports_capability(cap_id):
            raise ProviderCapabilityUnsupportedError(
                message=f"Capability '{operation}' not supported by fake provider",
                provider_id=self._provider_id,
                domain=self._domain,
                capability=operation,
            )

        if self.is_transient_failure:
            raise TimeoutError("Fake transient timeout error")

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
    """Centralized Provider Registry and Capability Matrix Manager (Step 1 - Step 4)."""

    def __init__(
        self,
        selection_engine: SelectionEngine | None = None,
        execution_engine: ProviderExecutionEngine | None = None,
    ) -> None:
        self._adapters: dict[str, BaseProviderAdapter] = {}
        self._rate_counters: dict[str, list[float]] = {}
        self.selection_engine = selection_engine or global_selection_engine
        self.execution_engine = execution_engine or global_execution_engine

    def register(
        self, adapter: BaseProviderAdapter, allow_override: bool = False
    ) -> None:
        """Registers a provider adapter by domain and stable provider_id (Step 1 & Step 3)."""
        key = f"{adapter.domain}:{adapter.provider_id}"

        # Step 3 Rule 2: Reject duplicate IDs at startup/registration
        if key in self._adapters and not allow_override:
            raise ValueError(
                f"Duplicate provider registration rejected: Provider ID '{adapter.provider_id}' "
                f"is already registered for domain '{adapter.domain}'"
            )

        # Step 3 Rule 2: Reject invalid capability declarations
        caps = adapter.get_capabilities()
        if not caps:
            raise ValueError(
                f"Invalid capability declaration for provider '{adapter.provider_id}': "
                f"get_capabilities() returned empty capability map"
            )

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
        mock_response_text: str = "Fake provider response OK",
        is_transient_failure: bool = False,
    ) -> FakeProviderAdapter:
        """Registers a fake provider adapter for isolated testing (Step 2 Acceptance)."""
        adapter = FakeProviderAdapter(
            provider_id=provider_id,
            domain=domain,
            supported_capabilities=capabilities,
            mock_response_text=mock_response_text,
            is_transient_failure=is_transient_failure,
        )
        self.register(adapter, allow_override=True)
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
            if capability is not None and not adapter.supports_capability(capability):
                continue
            if not self.is_enabled(domain, adapter.provider_id, tenant_id):
                continue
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
        region: str = "global",
        **kwargs: Any,
    ) -> ProviderResult:
        """
        Standardized registry execution route with deterministic selection & failover engine (Step 1 - Step 4).
        """
        ctx = context or ProviderContext(tenant_id=kwargs.get("tenant_id", "default"))
        cap_id = f"{domain}.{operation}" if "." not in operation else operation

        if provider_id:
            adapter = self.get_adapter(domain, provider_id)
            if not adapter:
                raise ProviderNotFoundError(
                    message=f"Requested provider adapter '{provider_id}' not found for domain '{domain}'",
                    provider_id=provider_id,
                    domain=domain,
                )
            if not adapter.supports_capability(cap_id):
                raise ProviderCapabilityUnsupportedError(
                    message=f"Provider '{provider_id}' does not support capability '{cap_id}'",
                    provider_id=provider_id,
                    domain=domain,
                    capability=cap_id,
                )
            return await adapter.execute(
                operation=operation, request=request, context=ctx, **kwargs
            )

        # Delegate execution with failover to execution engine (Step 4)
        return await self.execution_engine.execute_with_failover(
            registry=self,
            domain=domain,
            operation=operation,
            request=request,
            context=ctx,
            region=region,
            **kwargs,
        )


global_provider_registry = ProviderRegistry()
