"""
Centralized Provider Registry and Base Provider Adapter Contract.
Enforces standardized interface across flight, hotel, weather, and domain providers.
"""

import logging
from abc import ABC, abstractmethod
from typing import Any

from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.providers.registry")


class BaseProviderAdapter(ABC):
    """Abstract base class for all domain provider adapters."""

    def __init__(
        self,
        provider_id: str,
        domain: str,
        capabilities: list[str] | None = None,
    ):
        self.provider_id = provider_id
        self.domain = domain
        self.capabilities = capabilities or []

    @abstractmethod
    async def is_healthy(self) -> bool:
        """Health check for the upstream provider/MCP server."""

    @abstractmethod
    async def search(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        **kwargs: Any,
    ) -> ProviderResult:
        """Execute a search query through the provider adapter."""

    async def close(self) -> None:
        """Optional resource cleanup hook."""


class ProviderRegistry:
    """Registry managing domain provider adapters and selection policies."""

    def __init__(self):
        self._adapters: dict[str, BaseProviderAdapter] = {}

    def register(self, adapter: BaseProviderAdapter) -> None:
        """Register a new provider adapter."""
        key = f"{adapter.domain}:{adapter.provider_id}"
        self._adapters[key] = adapter
        logger.info(
            "Registered provider adapter '%s' for domain '%s' with capabilities %s",
            adapter.provider_id,
            adapter.domain,
            adapter.capabilities,
        )

    def get_adapter(self, domain: str, provider_id: str) -> BaseProviderAdapter | None:
        """Lookup an adapter by domain and provider ID."""
        key = f"{domain}:{provider_id}"
        return self._adapters.get(key)

    def select_adapter(
        self, domain: str, capability: str | None = None
    ) -> BaseProviderAdapter | None:
        """Select the first matching active adapter for a domain and capability."""
        for adapter in self._adapters.values():
            if adapter.domain == domain:
                if capability is None or capability in adapter.capabilities:
                    return adapter
        return None

    def list_adapters(self, domain: str | None = None) -> list[BaseProviderAdapter]:
        """List registered adapters optionally filtered by domain."""
        if domain is None:
            return list(self._adapters.values())
        return [a for a in self._adapters.values() if a.domain == domain]

    async def close_all(self) -> None:
        """Close all registered adapters."""
        for adapter in self._adapters.values():
            try:
                await adapter.close()
            except Exception as exc:
                logger.warning(
                    "Error closing adapter '%s': %s", adapter.provider_id, exc
                )


global_provider_registry = ProviderRegistry()
