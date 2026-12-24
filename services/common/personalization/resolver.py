"""Opt-in preference resolution with explicit precedence and explainable output.

Precedence hierarchy:
1. Tenant Policy Hard Constraints (immovable layer, overrides trip & user preferences)
2. Typed Current-Trip Preferences (overrides saved user preferences)
3. Saved User Preferences (opt-in, weighted, unexpired, non-sensitive inferred)
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from services.common.personalization.models import (
    CurrentTripPreferences,
    TenantPolicyConstraint,
)

SENSITIVE_PREFERENCE_KEYS = frozenset({"dietary_restrictions", "accessibility_needs"})


@dataclass(frozen=True)
class PreferenceContext:
    values: dict[str, Any]
    applied: tuple[str, ...]
    ignored: tuple[str, ...]
    enabled: bool
    inferred_enabled: bool = False
    tenant_constraints: tuple[str, ...] = ()
    weights: dict[str, float] | None = None
    typed_trip_preferences: CurrentTripPreferences | None = None
    typed_tenant_policy: TenantPolicyConstraint | None = None


def resolve_preferences(
    saved: dict[str, Any] | None,
    *,
    trip: dict[str, Any] | CurrentTripPreferences | None = None,
    inferred_opt_in: bool = False,
    relevant_fields: set[str] | None = None,
    tenant_policy: dict[str, Any] | TenantPolicyConstraint | None = None,
) -> PreferenceContext:
    """Resolve only relevant preferences.

    Precedence is Tenant Policy Constraint > Current-Trip Typed Instruction > Saved User Preference > Inferred Memory.
    Tenant policy is a separate hard-constraint layer and therefore wins all conflicts,
    including when the user has opted out of personalization or specified conflicting trip instructions.
    """
    saved = saved or {}

    typed_trip: CurrentTripPreferences | None = None
    if isinstance(trip, CurrentTripPreferences):
        typed_trip = trip
        trip_dict = trip.to_dict()
    elif isinstance(trip, dict):
        typed_trip = CurrentTripPreferences.from_dict(trip)
        trip_dict = trip
    else:
        trip_dict = {}

    typed_policy: TenantPolicyConstraint | None = None
    if isinstance(tenant_policy, TenantPolicyConstraint):
        typed_policy = tenant_policy
        policy_dict = tenant_policy.to_dict()
    elif isinstance(tenant_policy, dict):
        typed_policy = TenantPolicyConstraint.from_dict(
            saved.get("tenant_id", "default"), tenant_policy
        )
        policy_dict = tenant_policy
    else:
        policy_dict = {}

    enabled = bool(saved.get("personalization_enabled", False))
    saved_scope_allowed = saved.get("preference_scope", "user") == "user"
    inferred_enabled = bool(inferred_opt_in or saved.get("inferred_preferences_enabled", False))

    relevant = relevant_fields or {
        "preferred_currency",
        "preferred_pace",
        "budget_tier",
        "dietary_restrictions",
        "preferred_airlines",
        "preferred_hotel_chains",
        "accessibility_needs",
    }

    sources = saved.get("preference_sources", {})
    weights_source = saved.get("preference_weights", {})
    expirations = saved.get("preference_expirations", {})

    if not isinstance(sources, dict):
        sources = {}
    if not isinstance(weights_source, dict):
        weights_source = {}
    if not isinstance(expirations, dict):
        expirations = {}

    values: dict[str, Any] = {}
    weights: dict[str, float] = {}
    applied: set[str] = set()
    ignored: set[str] = set(relevant)

    # 1. Apply Saved User Preferences (if enabled and scoped)
    if enabled and saved_scope_allowed:
        for key in relevant:
            if key == "additional_preferences":
                continue
            if key not in saved or saved[key] in (None, "", [], {}):
                continue
            source = str(sources.get(key, "explicit")).casefold()
            if source == "inferred" and (not inferred_enabled or key in SENSITIVE_PREFERENCE_KEYS):
                continue
            if source == "user_confirmed" and not saved.get("preference_confirmed", True):
                continue
            if source not in {"explicit", "user_confirmed", "inferred"}:
                continue

            expires_at = expirations.get(key)
            if expires_at:
                try:
                    expiry = (
                        expires_at
                        if isinstance(expires_at, datetime)
                        else datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                    )
                    if expiry.tzinfo is None:
                        expiry = expiry.replace(tzinfo=UTC)
                    if expiry <= datetime.now(UTC):
                        continue
                except ValueError:
                    # Invalid expiry metadata is fail-closed
                    continue

            try:
                weight = float(weights_source.get(key, 1.0))
            except (TypeError, ValueError):
                continue
            if not 0.0 < weight <= 1.0:
                continue

            values[key] = saved[key]
            weights[key] = weight
            applied.add(key)

        additional = saved.get("additional_preferences", {})
        if (
            saved_scope_allowed
            and isinstance(additional, dict)
            and "additional_preferences" in relevant
        ):
            for key, value in additional.items():
                if value in (None, "", [], {}):
                    continue
                source = str(sources.get(key, "explicit")).casefold()
                if source == "inferred" and (
                    not inferred_enabled or key in SENSITIVE_PREFERENCE_KEYS
                ):
                    continue
                if source == "user_confirmed" and not saved.get("preference_confirmed", True):
                    continue
                if source not in {"explicit", "user_confirmed", "inferred"}:
                    continue

                expires_at = expirations.get(key)
                if expires_at:
                    try:
                        expiry = (
                            expires_at
                            if isinstance(expires_at, datetime)
                            else datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                        )
                        if expiry.tzinfo is None:
                            expiry = expiry.replace(tzinfo=UTC)
                        if expiry <= datetime.now(UTC):
                            continue
                    except ValueError:
                        continue

                try:
                    weight = float(weights_source.get(key, 1.0))
                except (TypeError, ValueError):
                    continue
                if not 0.0 < weight <= 1.0:
                    continue

                values[key] = value
                weights[key] = weight
                applied.add(key)
                applied.add("additional_preferences")

    # 2. Current trip typed instructions always override saved user preferences.
    for key, value in trip_dict.items():
        if (key in relevant or "additional_preferences" in relevant) and value not in (
            None,
            "",
            [],
            {},
        ):
            values[key] = value
            weights[key] = 1.0
            applied.add(key)

    # 3. Tenant policy is an unyielding hard-constraint layer. Apply it last to override conflicts.
    tenant_constraints: set[str] = set()
    for key, value in policy_dict.items():
        if value not in (None, "", [], {}):
            values[key] = value
            weights[key] = 1.0
            applied.add(key)
            tenant_constraints.add(key)

    ignored.difference_update(applied)

    return PreferenceContext(
        values=values,
        applied=tuple(sorted(applied)),
        ignored=tuple(sorted(ignored)),
        enabled=enabled,
        inferred_enabled=inferred_enabled if enabled else False,
        tenant_constraints=tuple(sorted(tenant_constraints)),
        weights={key: weights[key] for key in sorted(weights)},
        typed_trip_preferences=typed_trip,
        typed_tenant_policy=typed_policy,
    )
