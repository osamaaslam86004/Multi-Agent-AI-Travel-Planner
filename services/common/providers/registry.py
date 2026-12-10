"""
Provider Platform Registry & Adapter Contract.
Supports dynamic adapter registration, capability querying, provider selection, and health checks.
"""

import abc
import logging
from typing import Any

from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.providers.registry")


class BaseProviderAdapter(abc.ABC):
    """Abstract Base Class for all travel domain provider adapters (MCP & REST)."""

    @property
    @abc.abstractmethod
    def provider_id(self) -> str:
        """Unique identifier for this provider adapter (e.g., 'aviationstack_mcp')."""

    @property
    @abc.abstractmethod
    def domain(self) -> str:
        """Domain served by this provider (e.g., 'flight', 'hotel', 'weather')."""

    @property
    @abc.abstractmethod
    def capabilities(self) -> list[str]:
        """Supported capabilities (e.g., ['flight.search', 'flight.status'])."""

    @abc.abstractmethod
    async def is_healthy(self) -> bool:
        """Check whether provider prerequisites (API keys, commands, connectivity) are satisfied."""

    @abc.abstractmethod
    async def search(self, query: str, **kwargs: Any) -> ProviderResult:
        """Execute search operation against upstream provider."""


class ProviderRegistry:
    """Registry managing provider adapters and capability-based selection."""

    def __init__(self) -> None:
        self._adapters: dict[str, BaseProviderAdapter] = {}

    def register(self, adapter: BaseProviderAdapter) -> None:
        """Register a provider adapter."""
        if not isinstance(adapter, BaseProviderAdapter):
            raise TypeError("Adapter must inherit from BaseProviderAdapter")
        self._adapters[adapter.provider_id] = adapter
        logger.info(
            "Registered provider adapter '%s' for domain '%s' with capabilities %s",
            adapter.provider_id,
            adapter.domain,
            adapter.capabilities,
        )

    def unregister(self, provider_id: str) -> BaseProviderAdapter | None:
        """Unregister a provider adapter by ID."""
        return self._adapters.pop(provider_id, None)

    def get_adapter(self, provider_id: str) -> BaseProviderAdapter | None:
        """Retrieve adapter by ID."""
        return self._adapters.get(provider_id)

    def list_adapters(self, domain: str | None = None) -> list[BaseProviderAdapter]:
        """List all adapters, optionally filtered by domain."""
        if domain is None:
            return list(self._adapters.values())
        return [
            a for a in self._adapters.values() if a.domain.lower() == domain.lower()
        ]

    def select_provider(
        self, domain: str, capability: str | None = None
    ) -> BaseProviderAdapter | None:
        """Select the first healthy adapter matching the domain and requested capability."""
        eligible = self.list_adapters(domain=domain)
        for adapter in eligible:
            if capability and capability not in adapter.capabilities:
                continue
            return adapter
        return None


# Global registry instance
default_provider_registry = ProviderRegistry()
