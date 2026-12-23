"""Deterministic, explainable planning for domain-agent execution."""

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from services.common.agents.registry import DEFAULT_AGENT_REGISTRY, AgentRegistry


@dataclass(frozen=True)
class AgentExecutionPlan:
    plan_version: str
    registry_version: str
    selected_agents: tuple[str, ...]
    skipped_agents: tuple[dict[str, str], ...]
    execution_order: tuple[str, ...]
    budgets: dict[str, dict[str, int | float]]


class AgentPlanner:
    def __init__(self, registry: AgentRegistry = DEFAULT_AGENT_REGISTRY) -> None:
        self.registry = registry

    def plan(
        self,
        request: dict[str, Any],
        requested_domains: set[str] | None = None,
        tenant_allowed_agents: set[str] | None = None,
        available_cost_budget: float | None = None,
    ) -> AgentExecutionPlan:
        wanted = requested_domains or {
            d for cap in self.registry.all() for d in cap.domains if d != "synthesis"
        }
        allow = tenant_allowed_agents
        selected: set[str] = set()
        skipped: list[dict[str, str]] = []
        for cap in self.registry.all():
            if "synthesis" in cap.domains:
                continue
            if cap.mandatory or set(cap.domains) & wanted:
                if not cap.enabled or (
                    allow is not None and cap.agent_id not in allow and not cap.mandatory
                ):
                    skipped.append(
                        {"agent_id": cap.agent_id, "reason": "disabled_or_tenant_policy"}
                    )
                elif any(key not in request for key in cap.required_inputs):
                    skipped.append({"agent_id": cap.agent_id, "reason": "missing_required_input"})
                else:
                    selected.add(cap.agent_id)
            else:
                skipped.append({"agent_id": cap.agent_id, "reason": "domain_not_requested"})
        for cap in self.registry.all():
            if "synthesis" in cap.domains and cap.enabled:
                selected.add(cap.agent_id)
        changed = True
        while changed:
            changed = False
            for agent_id in tuple(selected):
                for dependency in self.registry.get(agent_id).dependencies:
                    if dependency not in selected:
                        dependency_capability = self.registry.get(dependency)
                        if not dependency_capability.enabled or (
                            allow is not None
                            and dependency not in allow
                            and not dependency_capability.mandatory
                        ):
                            # Tenant/environment policy may omit optional evidence agents;
                            # synthesis then receives an explicit degraded evidence set.
                            continue
                        selected.add(dependency)
                        changed = True
        ordered = tuple(agent for agent in self.registry.execution_order() if agent in selected)
        if available_cost_budget is not None:
            remaining = max(0.0, available_cost_budget)
            budget_selected: list[str] = []
            for agent in ordered:
                capability = self.registry.get(agent)
                if capability.mandatory or capability.cost_budget <= remaining:
                    budget_selected.append(agent)
                    if not capability.mandatory:
                        remaining -= capability.cost_budget
                else:
                    skipped.append({"agent_id": agent, "reason": "cost_budget_exhausted"})
            selected = set(budget_selected)
            ordered = tuple(budget_selected)
        material = {"selected": ordered, "request_keys": sorted(request), "domains": sorted(wanted)}
        version = sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:16]
        budgets = {
            agent: {
                "timeout_seconds": self.registry.get(agent).timeout_seconds,
                "max_attempts": self.registry.get(agent).max_attempts,
                "token_budget": self.registry.get(agent).token_budget,
                "cost_budget": self.registry.get(agent).cost_budget,
            }
            for agent in ordered
        }
        return AgentExecutionPlan(
            version, "phase6-agents-v1", ordered, tuple(skipped), ordered, budgets
        )
