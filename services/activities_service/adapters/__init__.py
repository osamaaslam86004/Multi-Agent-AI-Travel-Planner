"""
Activities Service Provider Adapters Package.
"""

from services.activities_service.adapters.activities_adapters import (
    ActivitiesProviderAdapter,
    ExpediaRecsMCPAdapter,
    GooglePlacesNewMCPAdapter,
    OSMOverpassMCPAdapter,
    PeekMCPAdapter,
    PredictHQMCPAdapter,
    TicketmasterMCPAdapter,
    TourRadarMCPAdapter,
    TripAdvisorContentMCPAdapter,
    USNPSMCPAdapter,
    ViatorExperiencesMCPAdapter,
    WebResearchFallbackMCPAdapter,
)

__all__ = [
    "ActivitiesProviderAdapter",
    "ExpediaRecsMCPAdapter",
    "GooglePlacesNewMCPAdapter",
    "OSMOverpassMCPAdapter",
    "PeekMCPAdapter",
    "PredictHQMCPAdapter",
    "TicketmasterMCPAdapter",
    "TourRadarMCPAdapter",
    "TripAdvisorContentMCPAdapter",
    "USNPSMCPAdapter",
    "ViatorExperiencesMCPAdapter",
    "WebResearchFallbackMCPAdapter",
]
