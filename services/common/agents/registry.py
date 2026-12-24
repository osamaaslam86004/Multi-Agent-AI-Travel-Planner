"""Agent capability registry, separate from external provider adapters."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentCapability:
    agent_id: str
    version: str
    domains: tuple[str, ...]
    required_inputs: tuple[str, ...] = ()
    optional_inputs: tuple[str, ...] = ()
    output_schema_version: str = "1.0"
    dependencies: tuple[str, ...] = ()
    priority: int = 100
    timeout_seconds: int = 90
    max_attempts: int = 2
    token_budget: int = 4096
    cost_budget: float = 1.0
    task_profile: str = "extraction"
    mandatory: bool = False
    enabled: bool = True


class AgentRegistry:
    def __init__(self, capabilities: tuple[AgentCapability, ...]) -> None:
        self._items = {cap.agent_id: cap for cap in capabilities}
        if len(self._items) != len(capabilities):
            raise ValueError("duplicate agent_id")
        for cap in capabilities:
            missing = set(cap.dependencies) - self._items.keys()
            if missing:
                raise ValueError(f"{cap.agent_id} has missing dependencies: {sorted(missing)}")
        self.execution_order()

    def get(self, agent_id: str) -> AgentCapability:
        return self._items[agent_id]

    def all(self) -> tuple[AgentCapability, ...]:
        return tuple(sorted(self._items.values(), key=lambda c: (c.priority, c.agent_id)))

    def execution_order(self) -> tuple[str, ...]:
        pending = set(self._items)
        ordered: list[str] = []
        while pending:
            ready = sorted(
                (name for name in pending if set(self._items[name].dependencies) <= set(ordered)),
                key=lambda name: (self._items[name].priority, name),
            )
            if not ready:
                raise ValueError("agent capability dependency graph contains a cycle")
            ordered.extend(ready)
            pending.difference_update(ready)
        return tuple(ordered)


DEFAULT_AGENT_REGISTRY = AgentRegistry(
    (
        AgentCapability(
            "travelbrain.flight",
            "1",
            ("flight",),
            ("origin", "destination", "dates"),
            priority=20,
        ),
        AgentCapability(
            "travelbrain.hotel",
            "1",
            ("hotel",),
            ("destination", "dates"),
            priority=30,
        ),
        AgentCapability(
            "travelbrain.weather",
            "1",
            ("weather",),
            ("destination", "dates"),
            priority=40,
        ),
        AgentCapability(
            "travelbrain.destination",
            "1",
            ("destination",),
            ("destination",),
            priority=50,
        ),
        AgentCapability(
            "travelbrain.activities",
            "1",
            ("activities",),
            ("destination",),
            priority=60,
        ),
        AgentCapability(
            "travelbrain.transport",
            "1",
            ("transport",),
            ("destination",),
            priority=70,
        ),
        AgentCapability(
            "travelbrain.requirements",
            "1",
            ("requirements",),
            ("destination",),
            priority=10,
            mandatory=True,
        ),
        AgentCapability(
            "travelbrain.synthesis",
            "1",
            ("synthesis",),
            dependencies=("travelbrain.requirements",),
            priority=100,
            task_profile="itinerary_synthesis",
            mandatory=True,
        ),
    )
)
