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
            domain
            for capability in self.registry.all()
            for domain in capability.domains
            if domain != "synthesis"
        }
        allowed = tenant_allowed_agents
        selected: set[str] = set()
        skipped: list[dict[str, str]] = []

        def skip_or_fail(agent_id: str, reason: str, *, mandatory: bool) -> None:
            if mandatory:
                raise ValueError(f"mandatory agent {agent_id} cannot be planned: {reason}")
            skipped.append({"agent_id": agent_id, "reason": reason})

        for capability in self.registry.all():
            if "synthesis" in capability.domains:
                continue
            requested = capability.mandatory or bool(set(capability.domains) & wanted)
            if not requested:
                skipped.append({"agent_id": capability.agent_id, "reason": "domain_not_requested"})
                continue
            if not capability.enabled:
                skip_or_fail(
                    capability.agent_id, "disabled_by_registry", mandatory=capability.mandatory
                )
                continue
            if allowed is not None and capability.agent_id not in allowed:
                skip_or_fail(
                    capability.agent_id,
                    "disabled_by_tenant_policy",
                    mandatory=capability.mandatory,
                )
                continue
            missing = sorted(
                key
                for key in capability.required_inputs
                if key not in request or request.get(key) is None or request.get(key) == ""
            )
            if missing:
                skip_or_fail(
                    capability.agent_id,
                    "missing_required_inputs:" + ",".join(missing),
                    mandatory=capability.mandatory,
                )
                continue
            selected.add(capability.agent_id)

        # Synthesis is a required final stage, but optional evidence agents may be omitted.
        synthesis = next(
            (capability for capability in self.registry.all() if "synthesis" in capability.domains),
            None,
        )
        if synthesis is not None:
            if not synthesis.enabled:
                skip_or_fail(synthesis.agent_id, "disabled_by_registry", mandatory=True)
            if allowed is not None and synthesis.agent_id not in allowed:
                skip_or_fail(synthesis.agent_id, "disabled_by_tenant_policy", mandatory=True)
            selected.add(synthesis.agent_id)

        # Resolve dependencies before applying budgets. Mandatory dependencies fail closed;
        # optional dependencies can be skipped, with the reason retained in the plan.
        changed = True
        while changed:
            changed = False
            for agent_id in tuple(selected):
                capability = self.registry.get(agent_id)
                for dependency in capability.dependencies:
                    if dependency in selected:
                        continue
                    dependency_capability = self.registry.get(dependency)
                    reason: str | None = None
                    if not dependency_capability.enabled:
                        reason = "dependency_disabled_by_registry"
                    elif allowed is not None and dependency not in allowed:
                        reason = "dependency_disabled_by_tenant_policy"
                    else:
                        missing = sorted(
                            key
                            for key in dependency_capability.required_inputs
                            if key not in request
                            or request.get(key) is None
                            or request.get(key) == ""
                        )
                        if missing:
                            reason = "dependency_missing_required_inputs:" + ",".join(missing)
                    if reason:
                        skip_or_fail(
                            dependency,
                            reason,
                            mandatory=dependency_capability.mandatory,
                        )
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

        capabilities = [
            {
                "agent_id": cap.agent_id,
                "version": cap.version,
                "domains": cap.domains,
                "required_inputs": cap.required_inputs,
                "optional_inputs": cap.optional_inputs,
                "output_schema_version": cap.output_schema_version,
                "dependencies": cap.dependencies,
                "priority": cap.priority,
                "timeout_seconds": cap.timeout_seconds,
                "max_attempts": cap.max_attempts,
                "token_budget": cap.token_budget,
                "cost_budget": cap.cost_budget,
                "task_profile": cap.task_profile,
                "mandatory": cap.mandatory,
                "enabled": cap.enabled,
            }
            for cap in self.registry.all()
        ]
        registry_version = sha256(
            json.dumps(capabilities, sort_keys=True, default=str).encode()
        ).hexdigest()[:16]
        budgets = {
            agent: {
                "timeout_seconds": self.registry.get(agent).timeout_seconds,
                "max_attempts": self.registry.get(agent).max_attempts,
                "token_budget": self.registry.get(agent).token_budget,
                "cost_budget": self.registry.get(agent).cost_budget,
            }
            for agent in ordered
        }
        material = {
            "request": request,
            "domains": sorted(wanted),
            "tenant_allowed_agents": sorted(allowed) if allowed is not None else None,
            "available_cost_budget": available_cost_budget,
            "registry_version": registry_version,
            "selected_agents": ordered,
            "skipped_agents": sorted(skipped, key=lambda item: (item["agent_id"], item["reason"])),
            "budgets": budgets,
        }
        version = sha256(
            json.dumps(material, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()[:16]
        return AgentExecutionPlan(
            version,
            registry_version,
            ordered,
            tuple(sorted(skipped, key=lambda item: (item["agent_id"], item["reason"]))),
            ordered,
            budgets,
        )
