"""
Activities Service Package (Phase 5.4).
Exposes ActivitiesProvider facade, domain contracts, normalizer, and ranking modules.
"""

from services.activities_service.contracts import (
    ActivityCapability,
    ActivityContext,
    ActivitySchedulingConstraint,
    ActivitySearchPayload,
    ResultStatus,
)
from services.activities_service.normalizer import (
    deduplicate_activities,
    extract_scheduling_constraints,
    normalize_activity_entity,
)
from services.activities_service.provider import ActivitiesProvider
from services.activities_service.ranking import (
    match_rain_alternatives,
    rank_activities,
)

__all__ = [
    "ActivitiesProvider",
    "ActivityCapability",
    "ActivityContext",
    "ActivitySchedulingConstraint",
    "ActivitySearchPayload",
    "ResultStatus",
    "deduplicate_activities",
    "extract_scheduling_constraints",
    "match_rain_alternatives",
    "normalize_activity_entity",
    "rank_activities",
]
