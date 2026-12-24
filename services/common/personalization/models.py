"""Typed preference models for TravelBrain AI personalization and governance.

Provides typed objects for CurrentTripPreferences, TenantPolicyConstraint,
and UserPreferenceProfile, eliminating reliance on unstructured free-text prompt precedence.
"""

from typing import Any, Self

from pydantic import BaseModel, Field


class CurrentTripPreferences(BaseModel):
    """Typed current-trip instructions and preference overrides.

    Current-trip preferences outrank saved user preferences during resolution.
    """

    preferred_currency: str | None = None
    preferred_pace: str | None = None
    budget_tier: str | None = None
    dietary_restrictions: list[str] = Field(default_factory=list)
    preferred_airlines: list[str] = Field(default_factory=list)
    preferred_hotel_chains: list[str] = Field(default_factory=list)
    accessibility_needs: list[str] = Field(default_factory=list)
    additional_preferences: dict[str, Any] = Field(default_factory=dict)
    max_budget: float | None = None
    travel_style: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert non-empty trip preference fields to a dictionary for resolution."""
        res: dict[str, Any] = {}
        if self.preferred_currency:
            res["preferred_currency"] = self.preferred_currency
        if self.preferred_pace:
            res["preferred_pace"] = self.preferred_pace
        if self.budget_tier:
            res["budget_tier"] = self.budget_tier
        if self.dietary_restrictions:
            res["dietary_restrictions"] = list(self.dietary_restrictions)
        if self.preferred_airlines:
            res["preferred_airlines"] = list(self.preferred_airlines)
        if self.preferred_hotel_chains:
            res["preferred_hotel_chains"] = list(self.preferred_hotel_chains)
        if self.accessibility_needs:
            res["accessibility_needs"] = list(self.accessibility_needs)
        if self.additional_preferences:
            res["additional_preferences"] = dict(self.additional_preferences)
        if self.max_budget is not None:
            res["max_budget"] = self.max_budget
        if self.travel_style:
            res["travel_style"] = self.travel_style
        return res

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Self:
        """Construct CurrentTripPreferences safely from a dictionary."""
        if not data:
            return cls()
        known_fields = set(cls.model_fields.keys())
        kwargs: dict[str, Any] = {}
        additional: dict[str, Any] = {}

        for k, v in data.items():
            if v in (None, "", [], {}):
                continue
            if k in known_fields:
                kwargs[k] = v
            else:
                additional[k] = v

        if additional:
            existing_add = kwargs.get("additional_preferences", {})
            if isinstance(existing_add, dict):
                merged = {**existing_add, **additional}
                kwargs["additional_preferences"] = merged

        return cls(**kwargs)

    @classmethod
    def from_query(cls, query: str, extracted_params: dict[str, Any] | None = None) -> Self:
        """Parse typed current-trip preferences from query context and structured parameters."""
        base = cls.from_dict(extracted_params or {})
        q_lower = query.lower()

        # Extract common currency hints if not explicitly set
        if not base.preferred_currency:
            if "eur" in q_lower or "euro" in q_lower or "€" in query:
                base.preferred_currency = "EUR"
            elif "gbp" in q_lower or "pound" in q_lower or "£" in query:
                base.preferred_currency = "GBP"
            elif "jpy" in q_lower or "yen" in q_lower or "¥" in query:
                base.preferred_currency = "JPY"
            elif "usd" in q_lower or "dollar" in q_lower or "$" in query:
                base.preferred_currency = "USD"

        # Extract pace hints
        if not base.preferred_pace:
            if any(w in q_lower for w in ("fast-paced", "packed", "intense", "busy")):
                base.preferred_pace = "fast"
            elif any(w in q_lower for w in ("relaxed", "slow", "leisurely", "easygoing")):
                base.preferred_pace = "relaxed"
            elif "moderate" in q_lower:
                base.preferred_pace = "moderate"

        # Extract budget hints
        if not base.budget_tier:
            if any(w in q_lower for w in ("luxury", "vip", "5-star", "premium")):
                base.budget_tier = "luxury"
            elif any(w in q_lower for w in ("budget", "cheap", "backpack", "economical")):
                base.budget_tier = "budget"

        # Extract dietary hints
        if "vegan" in q_lower and "vegan" not in base.dietary_restrictions:
            base.dietary_restrictions.append("vegan")
        if "vegetarian" in q_lower and "vegetarian" not in base.dietary_restrictions:
            base.dietary_restrictions.append("vegetarian")
        if "halal" in q_lower and "halal" not in base.dietary_restrictions:
            base.dietary_restrictions.append("halal")
        if "kosher" in q_lower and "kosher" not in base.dietary_restrictions:
            base.dietary_restrictions.append("kosher")

        return base


class TenantPolicyConstraint(BaseModel):
    """Typed tenant-level hard constraint policy.

    Tenant constraints act as an immovable hard-constraint layer that wins over
    user preferences and current-trip instructions.
    """

    tenant_id: str = "default"
    hard_constraints: dict[str, Any] = Field(default_factory=dict)
    max_daily_budget: float | None = None
    max_total_budget: float | None = None
    restricted_airlines: list[str] = Field(default_factory=list)
    restricted_hotel_chains: list[str] = Field(default_factory=list)
    prohibited_destinations: list[str] = Field(default_factory=list)
    mandatory_currency: str | None = None
    mandatory_safety_level: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert non-empty tenant policy constraints to a dictionary for resolution."""
        res: dict[str, Any] = dict(self.hard_constraints)
        if self.mandatory_currency:
            res["preferred_currency"] = self.mandatory_currency
        if self.max_daily_budget is not None:
            res["max_daily_budget"] = self.max_daily_budget
        if self.max_total_budget is not None:
            res["max_total_budget"] = self.max_total_budget
        if self.restricted_airlines:
            res["restricted_airlines"] = list(self.restricted_airlines)
        if self.restricted_hotel_chains:
            res["restricted_hotel_chains"] = list(self.restricted_hotel_chains)
        if self.prohibited_destinations:
            res["prohibited_destinations"] = list(self.prohibited_destinations)
        if self.mandatory_safety_level:
            res["mandatory_safety_level"] = self.mandatory_safety_level
        return res

    @classmethod
    def from_dict(cls, tenant_id: str, data: dict[str, Any] | None) -> Self:
        """Construct TenantPolicyConstraint safely from raw policy dictionary."""
        if not data:
            return cls(tenant_id=tenant_id)
        known_fields = set(cls.model_fields.keys()) - {"tenant_id"}
        kwargs: dict[str, Any] = {"tenant_id": tenant_id}
        hard_constraints: dict[str, Any] = {}

        for k, v in data.items():
            if v in (None, "", [], {}):
                continue
            if k in known_fields:
                kwargs[k] = v
            else:
                hard_constraints[k] = v

        if hard_constraints:
            existing_hc = kwargs.get("hard_constraints", {})
            if isinstance(existing_hc, dict):
                kwargs["hard_constraints"] = {**existing_hc, **hard_constraints}

        return cls(**kwargs)
