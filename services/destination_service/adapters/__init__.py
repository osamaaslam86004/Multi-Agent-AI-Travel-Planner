"""
Destination Service MCP Adapters Package (Phase 5.3 & Destination Provider Matrix).
"""

from services.destination_service.adapters.destination_adapters import (
    DestinationProviderAdapter,
    GooglePlacesNewMCPAdapter,
    OfficialTourismWebMCPAdapter,
    OpenMeteoMCPAdapter,
    OSMOverpassMCPAdapter,
    PredictHQMCPAdapter,
    TripAdvisorContentMCPAdapter,
    USNPSMCPAdapter,
    WebResearchFallbackMCPAdapter,
)
from services.destination_service.adapters.duckduckgo_mcp import (
    DuckDuckGoMCPDestinationAdapter,
)
from services.destination_service.adapters.tavily_mcp import TavilyMCPDestinationAdapter

__all__ = [
    "DestinationProviderAdapter",
    "DuckDuckGoMCPDestinationAdapter",
    "GooglePlacesNewMCPAdapter",
    "OSMOverpassMCPAdapter",
    "OfficialTourismWebMCPAdapter",
    "OpenMeteoMCPAdapter",
    "PredictHQMCPAdapter",
    "TavilyMCPDestinationAdapter",
    "TripAdvisorContentMCPAdapter",
    "USNPSMCPAdapter",
    "WebResearchFallbackMCPAdapter",
]
