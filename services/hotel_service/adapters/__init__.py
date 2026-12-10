"""
Hotel Service Adapters.
"""

from services.hotel_service.adapters.duckduckgo_mcp import DuckDuckGoMCPAdapter
from services.hotel_service.adapters.tavily_mcp import TavilyMCPAdapter

__all__ = [
    "DuckDuckGoMCPAdapter",
    "TavilyMCPAdapter",
]
