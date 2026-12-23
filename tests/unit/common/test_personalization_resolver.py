from services.common.personalization import resolve_preferences


def test_opt_out_keeps_saved_preferences_out_of_context() -> None:
    context = resolve_preferences({"personalization_enabled": False, "preferred_pace": "fast"})
    assert context.values == {}
    assert not context.enabled


def test_trip_instruction_overrides_saved_and_inferred_requires_opt_in() -> None:
    saved = {
        "personalization_enabled": True,
        "preferred_pace": "fast",
        "budget_tier": "luxury",
        "preference_sources": {"preferred_pace": "inferred"},
    }
    context = resolve_preferences(saved, trip={"preferred_pace": "relaxed"})
    assert context.values["preferred_pace"] == "relaxed"
    assert context.values["budget_tier"] == "luxury"
    assert "preferred_pace" in context.applied


def test_inferred_saved_value_is_removed_without_separate_opt_in() -> None:
    saved = {
        "personalization_enabled": True,
        "preferred_pace": "fast",
        "preference_sources": {"preferred_pace": "inferred"},
    }
    context = resolve_preferences(saved)
    assert "preferred_pace" not in context.values
