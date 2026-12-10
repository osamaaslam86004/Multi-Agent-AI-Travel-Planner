"""
Tavily MCP Adapter implementation for Hotel Agent Service (Tier 1 Default).
Uses Tavily MCP Server via stdio transport.
"""

import logging
from typing import Any

from services.common.providers.registry import BaseProviderAdapter
from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.hotel_service.adapters.tavily_mcp")


class TavilyMCPAdapter(BaseProviderAdapter):
    """Adapter wrapping Tavily MCP Server for accommodation search."""

    def __init__(self, provider: Any):
        super().__init__(
            provider_id="tavily_mcp",
            domain="hotel",
            capabilities=["hotel.search", "hotel.recommendations"],
        )
        self.provider = provider

    async def is_healthy(self) -> bool:
        """Check if Tavily API key / MCP command is configured."""
        try:
            key = self.provider._resolve_tavily_api_key()
            return bool(key)
        except Exception:
            return False

    async def search(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        **kwargs: Any,
    ) -> ProviderResult:
        """Execute hotel search using Tavily MCP Server."""
        target = destination or query
        return await self.provider.search_hotels(
            query=query,
            destination=destination,
            dates=dates,
            tenant_id=tenant_id,
        )

    async def close(self) -> None:
        """Close provider resources."""
        await self.provider.close()
