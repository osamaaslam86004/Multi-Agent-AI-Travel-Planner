"""Consent enforcement and inferred preference governance rules for personalization."""

from typing import Any

from services.common.personalization.resolver import SENSITIVE_PREFERENCE_KEYS


def check_personalization_consent(prefs: dict[str, Any] | None) -> bool:
    """Return True if the user has explicitly consented to personalization."""
    if not prefs:
        return False
    enabled = bool(prefs.get("personalization_enabled", False))
    scope_allowed = prefs.get("preference_scope", "user") == "user"
    return enabled and scope_allowed


def is_sensitive_attribute(key: str) -> bool:
    """Return True if the preference key is classified as sensitive (e.g. dietary or accessibility)."""
    return key in SENSITIVE_PREFERENCE_KEYS


def validate_inferred_preference(key: str, value: Any, inferred_opt_in: bool) -> bool:
    """Validate whether an inferred preference can be legally and ethically applied.

    Sensitive attributes (dietary, accessibility) can NEVER be inferred.
    Inferred preferences require explicit user opt-in for inference memory.
    """
    if is_sensitive_attribute(key):
        return False
    if not inferred_opt_in:
        return False
    if value in (None, "", [], {}):
        return False
    return True
