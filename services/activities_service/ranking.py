"""
Activity Ranking and Rain Alternative Matching (Step 17 & Step 18).
Provides category filtering, family/accessibility suitability ranking,
and weather-matched indoor rain alternative selection.
"""

from typing import Any

from services.common.provider_models import (
    ActivityEntity,
    IndoorOutdoorClassification,
)

INDOOR_CATEGORIES = {
    "museum",
    "art_gallery",
    "gallery",
    "cooking_class",
    "aquarium",
    "theater",
    "theatre",
    "indoor_entertainment",
    "workshop",
    "spa",
    "exhibition",
}


def rank_activities(
    activities: list[ActivityEntity],
    category: str | None = None,
    max_price: float | None = None,
    family_only: bool = False,
    accessible_only: bool = False,
) -> list[ActivityEntity]:
    """
    Rank and filter activities according to category preferences, budget limits,
    family suitability, and accessibility constraints (Step 17).
    """
    filtered: list[ActivityEntity] = []

    for act in activities:
        # Category filter
        if category:
            cat_norm = category.lower().strip()
            if (
                cat_norm not in act.category.lower()
                and act.category.lower() not in cat_norm
            ):
                continue

        # Family suitability filter (if strictly requested)
        if family_only and act.family_suitable is False:
            continue

        # Accessibility filter (if strictly requested)
        if accessible_only and act.accessible is False:
            continue

        # Price filter
        if max_price is not None and act.ticket_prices:
            min_price = min(p.amount for p in act.ticket_prices)
            if float(min_price) > max_price:
                continue

        filtered.append(act)

    # Sort by rating (descending), review count (descending), official flag, duration
    def score_activity(act: ActivityEntity) -> float:
        score = 0.0
        if act.is_official:
            score += 10.0
        if act.rating is not None:
            score += act.rating * 2.0
        if act.review_count is not None:
            score += min(act.review_count / 100.0, 5.0)
        if act.family_suitable:
            score += 1.0
        if act.accessible:
            score += 1.0
        return score

    filtered.sort(key=score_activity, reverse=True)
    return filtered


def match_rain_alternatives(
    activities: list[ActivityEntity],
    weather_forecast: list[dict[str, Any]] | None = None,
) -> tuple[list[ActivityEntity], list[str]]:
    """
    Generate rain alternatives by matching indoor activities to trip dates/weather (Step 18 & Matrix Note).
    If no provider supplies explicit indoor metadata, returns candidates with indoor_outdoor = UNKNOWN
    and flags RAIN_ALTERNATIVE_UNVERIFIED without promising live availability or opening status.
    """
    flags: list[str] = []
    indoor_matches: list[ActivityEntity] = []
    unverified_candidates: list[ActivityEntity] = []

    for act in activities:
        # 1. Explicit indoor classification or category
        is_explicit_indoor = (
            act.indoor_outdoor == IndoorOutdoorClassification.INDOOR
            or act.category.lower() in INDOOR_CATEGORIES
        )
        if is_explicit_indoor:
            indoor_matches.append(act)
        elif act.indoor_outdoor == IndoorOutdoorClassification.UNKNOWN:
            unverified_candidates.append(act)

    if indoor_matches:
        return indoor_matches, flags

    # Fallback when no explicit indoor metadata was provided by upstream providers
    flags.append("RAIN_ALTERNATIVE_UNVERIFIED")
    return unverified_candidates, flags
