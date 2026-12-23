import pytest

from services.common.prompts.registry import (
    PromptDefinition,
    PromptRegistry,
    default_prompt_registry,
)


def test_registered_prompt_renders_required_variables_and_bounds_values() -> None:
    prompt = default_prompt_registry.get("travelbrain.itinerary.synthesis")
    rendered = prompt.render({"request": "Paris", "evidence": "provider data", "metadata": "fresh"})
    assert "Paris" in rendered
    assert "provider data" in rendered
    with pytest.raises(ValueError, match="missing"):
        prompt.render({"request": "Paris", "evidence": "provider data"})
    with pytest.raises(ValueError, match="bounded"):
        prompt.render({"request": "x" * 16001, "evidence": "", "metadata": ""})


def test_prompt_activation_requires_review_and_keeps_revisions_immutable() -> None:
    definition = PromptDefinition(
        "p", "r1", "summary", "team", "desc", "{input}", frozenset({"input"})
    )
    registry = PromptRegistry((definition,))
    with pytest.raises(PermissionError):
        registry.activate("p", "r1", approved_revisions=frozenset())
    registry.activate("p", "r1", approved_revisions=frozenset({"r1"}))
    assert registry.get("p").revision == "r1"
