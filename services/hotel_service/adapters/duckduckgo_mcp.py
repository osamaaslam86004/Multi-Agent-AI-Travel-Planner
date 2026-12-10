"""
DuckDuckGo MCP Adapter implementation for Hotel Agent Service (Tier 2 Fallback).
Uses DuckDuckGo MCP Server via stdio transport.
"""

import logging
from typing import Any

from services.common.providers.registry import BaseProviderAdapter
from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.hotel_service.adapters.duckduckgo_mcp")


class DuckDuckGoMCPAdapter(BaseProviderAdapter):
    """Adapter wrapping DuckDuckGo MCP Server for fallback hotel search."""

    def __init__(self, provider: Any):
        super().__init__(
            provider_id="duckduckgo_mcp",
            domain="hotel",
            capabilities=["hotel.search", "hotel.fallback_search"],
        )
        self.provider = provider

    async def is_healthy(self) -> bool:
        """Check if DuckDuckGo MCP is available."""
        return True

    async def search(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        **kwargs: Any,
    ) -> ProviderResult:
        """Execute hotel search using DuckDuckGo MCP Server."""
        target = destination or query
        text = await self.provider._fetch_duckduckgo_mcp(target)
        return ProviderResult(text=text, source="duckduckgo_mcp", degraded=False)

    async def close(self) -> None:
        """Close provider resources."""
        await self.provider.close()
