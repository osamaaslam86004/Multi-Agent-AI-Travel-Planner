"""
Requirements Provider Adapters Package (Phase 5.6 - Step 21).
"""

from services.requirements_service.adapters.requirements_adapters import (
    DepartiMCPAdapter,
    OfficialGovWebMCPAdapter,
    OriznVisaMCPAdapter,
    SabreVisaMCPAdapter,
    TravelAdvisoryMCPAdapter,
    WebResearchFallbackMCPAdapter,
    register_requirements_adapters,
)

__all__ = [
    "DepartiMCPAdapter",
    "OfficialGovWebMCPAdapter",
    "OriznVisaMCPAdapter",
    "SabreVisaMCPAdapter",
    "TravelAdvisoryMCPAdapter",
    "WebResearchFallbackMCPAdapter",
    "register_requirements_adapters",
]
