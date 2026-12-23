"""Opt-in preference resolution with explicit precedence and explainable output."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PreferenceContext:
    values: dict[str, Any]
    applied: tuple[str, ...]
    ignored: tuple[str, ...]
    enabled: bool
    inferred_enabled: bool = False


def resolve_preferences(
    saved: dict[str, Any] | None,
    *,
    trip: dict[str, Any] | None = None,
    inferred_opt_in: bool = False,
    relevant_fields: set[str] | None = None,
    tenant_policy: dict[str, Any] | None = None,
) -> PreferenceContext:
    saved = saved or {}
    enabled = bool(saved.get("personalization_enabled", False))
    relevant = relevant_fields or {
        "preferred_currency",
        "preferred_pace",
        "budget_tier",
        "dietary_restrictions",
        "preferred_airlines",
        "preferred_hotel_chains",
        "accessibility_needs",
    }
    if not enabled:
        return PreferenceContext({}, (), tuple(sorted(relevant)), False, False)
    inferred_opt_in = inferred_opt_in or bool(saved.get("inferred_preferences_enabled", False))
    values = {
        key: saved[key] for key in relevant if key in saved and saved[key] not in (None, "", [], {})
    }
    applied = set(values)
    for key, value in (trip or {}).items():
        if key in relevant:
            values[key] = value
            applied.add(key)
    for key, value in (tenant_policy or {}).items():
        if key in relevant:
            values[key] = value
            applied.add(key)
    ignored = set(relevant) - applied
    if not inferred_opt_in:
        ignored.update(
            k for k, source in saved.get("preference_sources", {}).items() if source == "inferred"
        )
        for key in ignored:
            if saved.get("preference_sources", {}).get(key) == "inferred" and key not in (
                trip or {}
            ):
                values.pop(key, None)
                applied.discard(key)
    return PreferenceContext(
        values, tuple(sorted(applied)), tuple(sorted(ignored)), True, inferred_opt_in
    )
