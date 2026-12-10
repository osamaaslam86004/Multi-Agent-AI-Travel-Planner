"""
AviationStack MCP Provider Adapter.
"""

from typing import Any

from services.common.providers.registry import BaseProviderAdapter
from services.common.schemas import ProviderResult


class AviationStackMCPAdapter(BaseProviderAdapter):
    """Adapter wrapping FlightProvider's AviationStack MCP execution."""

    def __init__(self, provider: Any = None) -> None:
        self._provider = provider

    @property
    def provider(self) -> Any:
        if self._provider is None:
            from services.flight_service.provider import FlightProvider

            self._provider = FlightProvider()
        return self._provider

    @property
    def provider_id(self) -> str:
        return "aviationstack_mcp"

    @property
    def domain(self) -> str:
        return "flight"

    @property
    def capabilities(self) -> list[str]:
        return ["flight.search", "flight.status", "flight.airport_info"]

    async def is_healthy(self) -> bool:
        return bool(self.provider._resolve_api_key())

    async def search(self, query: str, **kwargs: Any) -> ProviderResult:
        return await self.provider.search_flights(query, **kwargs)
