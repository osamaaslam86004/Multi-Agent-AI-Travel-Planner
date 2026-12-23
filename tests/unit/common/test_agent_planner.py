import pytest

from services.common.agents.planner import AgentPlanner
from services.common.agents.registry import AgentCapability, AgentRegistry


def test_planner_is_deterministic_and_keeps_mandatory_requirements() -> None:
    planner = AgentPlanner()
    request = {"origin": "LHR", "destination": "Paris", "dates": "2027-01-01"}
    first = planner.plan(request, {"flight"})
    second = planner.plan(request, {"flight"})
    assert first == second
    assert "travelbrain.flight" in first.selected_agents
    assert "travelbrain.requirements" in first.selected_agents
    assert "travelbrain.synthesis" in first.selected_agents
    assert first.execution_order.index("travelbrain.requirements") < first.execution_order.index(
        "travelbrain.synthesis"
    )


def test_registry_rejects_dependency_cycle() -> None:
    with pytest.raises(ValueError, match="cycle"):
        AgentRegistry(
            (
                AgentCapability("a", "1", ("a",), dependencies=("b",)),
                AgentCapability("b", "1", ("b",), dependencies=("a",)),
            )
        )
