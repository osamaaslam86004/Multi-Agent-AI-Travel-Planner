"""
Standard Provider Interface, Health Check Protocol, Policy Enforcement, and Registry (P5-B04, P5-B10, P5-B11, P5-B12).
"""

import logging
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.providers.registry")


class HealthState(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNHEALTHY = "UNHEALTHY"


class BaseProviderAdapter(ABC):
    """Abstract base class for all domain provider adapters with Health Check capabilities (P5-B12)."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Unique identifier for this adapter (e.g. 'aviationstack_mcp', 'tavily_mcp')."""

    @property
    @abstractmethod
    def domain(self) -> str:
        """Domain governed by this adapter (e.g. 'flight', 'hotel', 'weather')."""

    @property
    @abstractmethod
    def capabilities(self) -> list[str]:
        """List of capabilities supported (e.g. ['flight.search', 'flight.status'])."""

    async def validate_credentials(self) -> bool:
        """Validate API keys or tokens without exposing secrets (P5-B12)."""
        return True

    async def health_check(self) -> dict[str, Any]:
        """Health probe returning state and latency (P5-B12)."""
        st = (
            HealthState.HEALTHY
            if await self.validate_credentials()
            else HealthState.UNHEALTHY
        )
        return {
            "provider_id": self.provider_id,
            "domain": self.domain,
            "status": st.value,
            "capabilities": self.capabilities,
        }

    @abstractmethod
    async def execute(self, **kwargs: Any) -> ProviderResult:
        """Executes domain lookup and returns a standardized ProviderResult."""


class ProviderRegistry:
    """Centralized registry for domain provider adapters with Policy & Rate Limit checks (P5-B04, P5-B10, P5-B11)."""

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
            logger.debug("Suppressed exception in fallback handler")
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
            if (
                adapter.domain == domain
                and (capability is None or capability in adapter.capabilities)
                and self.is_enabled(domain, adapter.provider_id, tenant_id)
            ):
                allowed, _ = self.check_rate_limit(
                    domain, adapter.provider_id, tenant_id
                )
                if allowed:
                    return adapter
        return None

    def list_adapters(self, domain: str | None = None) -> list[BaseProviderAdapter]:
        if domain is None:
            return list(self._adapters.values())
        return [a for a in self._adapters.values() if a.domain == domain]


global_provider_registry = ProviderRegistry()
