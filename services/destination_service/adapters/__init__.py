"""
Destination Service MCP Adapters Package.
"""

from services.destination_service.adapters.duckduckgo_mcp import (
    DuckDuckGoMCPDestinationAdapter,
)
from services.destination_service.adapters.tavily_mcp import TavilyMCPDestinationAdapter

__all__ = ["DuckDuckGoMCPDestinationAdapter", "TavilyMCPDestinationAdapter"]
