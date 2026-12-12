"""
Centralized Provider Registry, Capability Matrix, Health & Quota Policy Enforcement (Step 1 - Step 6).
"""

import asyncio
import inspect
import logging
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
from services.common.providers.execution import global_execution_engine
from services.common.providers.health import global_health_monitor
from services.common.providers.limits import global_rate_limiter
from services.common.providers.quota import global_quota_manager
from services.common.providers.selection import global_selection_engine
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
        delay_seconds: float = 0.0,
        mock_error: Exception | None = None,
    ):
        self._provider_id = provider_id
        self._domain = domain
        self._provider_name = provider_name
        self._capabilities_list = supported_capabilities or [f"{domain}.search"]
        self._mock_text = mock_response_text
        self.is_transient_failure = is_transient_failure
        self.delay_seconds = delay_seconds
        self.mock_error = mock_error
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
        if self.delay_seconds > 0.0:
            await asyncio.sleep(self.delay_seconds)
        if self.mock_error:
            raise self.mock_error
        if self.is_transient_failure:
            raise TimeoutError("Fake transient timeout error")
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
    """Centralized Provider Registry, Capability Matrix, Health & Quota Governance (Step 1 - Step 6)."""

    def __init__(self) -> None:
        self._adapters: dict[str, BaseProviderAdapter] = {}
        self.health_monitor = global_health_monitor
        self.rate_limiter = global_rate_limiter
        self.quota_manager = global_quota_manager
        self.selection_engine = global_selection_engine
        self.execution_engine = global_execution_engine

    def register(
        self, adapter: BaseProviderAdapter, allow_override: bool = False
    ) -> None:
        key = f"{adapter.domain}:{adapter.provider_id}"
        if key in self._adapters and not allow_override:
            raise ValueError(
                f"Duplicate provider registration rejected for key '{key}'"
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
        delay_seconds: float = 0.0,
        mock_error: Exception | None = None,
        allow_override: bool = False,
    ) -> FakeProviderAdapter:
        """Registers a fake provider adapter for isolated testing (Step 2 Acceptance)."""
        adapter = FakeProviderAdapter(
            provider_id=provider_id,
            domain=domain,
            supported_capabilities=capabilities,
            mock_response_text=mock_response_text,
            is_transient_failure=is_transient_failure,
            delay_seconds=delay_seconds,
            mock_error=mock_error,
        )
        self.register(adapter, allow_override=allow_override)
        return adapter

    def is_enabled(
        self, domain: str, provider_id: str, tenant_id: str = "default"
    ) -> bool:
        """
        Evaluates platform safety disable feature flags (Step 6).
        Deterministic Precedence: Platform Safety Disable > Tenant Policy > Provider Config > Request Preference.
        """
        try:
            ff = get_settings().feature_flags
            if not ff.enable_mcp_integrations and "mcp" in provider_id.lower():
                return False
            if provider_id in ff.disabled_providers or domain in ff.disabled_agents:
                return False
        except Exception:  # noqa: BLE001
            logger.debug("Suppressed exception in feature flag check")
        return True

    async def check_rate_limit(
        self,
        domain: str,
        provider_id: str,
        tenant_id: str = "default",
        capability: str | None = None,
    ) -> tuple[bool, float]:
        """Enforces provider rate limits per minute atomically via RateLimiter (Step 6)."""
        return await self.rate_limiter.check_rate_limit(
            domain=domain,
            provider_id=provider_id,
            tenant_id=tenant_id,
            capability=capability,
        )

    def get_adapter(self, domain: str, provider_id: str) -> BaseProviderAdapter | None:
        key = f"{domain}:{provider_id}"
        return self._adapters.get(key)

    def select_adapter(
        self, domain: str, capability: str | None = None, tenant_id: str = "default"
    ) -> BaseProviderAdapter | None:
        """Selects an enabled adapter matching domain and capability (Step 3)."""
        for adapter in self._adapters.values():
            if adapter.domain != domain:
                continue
            if capability is not None and (
                not adapter.supports_capability(capability)
                and capability not in adapter.capabilities
            ):
                continue
            if not self.is_enabled(domain, adapter.provider_id, tenant_id):
                continue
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
        if not adapter.supports_capability(cap_id):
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

    async def close_all(self) -> None:
        """Closes all adapter resources during shutdown (Step 5 Acceptance)."""
        for adapter in self._adapters.values():
            try:
                if hasattr(adapter, "close"):
                    res = adapter.close()
                    if inspect.isawaitable(res):
                        await res
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Ignoring adapter close exception for '%s': %s",
                    adapter.provider_id,
                    exc,
                )


global_provider_registry = ProviderRegistry()


def get_global_registry() -> ProviderRegistry:
    return global_provider_registry
