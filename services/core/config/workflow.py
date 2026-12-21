"""Workflow Orchestration & Timeout Settings."""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class WorkflowSettings(BaseDomainSettings):
    planning_timeout_seconds: float = Field(
        default=300.0, description="Overall workflow deadline in seconds"
    )
    domain_timeout_seconds: float = Field(
        default=90.0, description="Individual domain provider deadline"
    )
    synthesis_timeout_seconds: float = Field(
        default=120.0, description="Synthesis deadline in seconds"
    )
    worker_heartbeat_seconds: float = Field(
        default=15.0, description="Durable heartbeat interval in seconds"
    )
    stale_workflow_seconds: float = Field(
        default=240.0,
        description="Stale execution heartbeat threshold; exceeds provider and synthesis execution budgets",
    )
    max_domain_attempts: int = Field(
        default=3, description="Default maximum attempts per domain"
    )
    flight_timeout_seconds: float | None = Field(default=None, ge=1)
    hotel_timeout_seconds: float | None = Field(default=None, ge=1)
    weather_timeout_seconds: float | None = Field(default=None, ge=1)
    destination_timeout_seconds: float | None = Field(default=None, ge=1)
    activities_timeout_seconds: float | None = Field(default=None, ge=1)
    transport_timeout_seconds: float | None = Field(default=None, ge=1)
    requirements_timeout_seconds: float | None = Field(default=None, ge=1)
    flight_max_attempts: int | None = Field(default=None, ge=1)
    hotel_max_attempts: int | None = Field(default=None, ge=1)
    weather_max_attempts: int | None = Field(default=None, ge=1)
    destination_max_attempts: int | None = Field(default=None, ge=1)
    activities_max_attempts: int | None = Field(default=None, ge=1)
    transport_max_attempts: int | None = Field(default=None, ge=1)
    requirements_max_attempts: int | None = Field(default=None, ge=1)
    retry_backoff_base_seconds: float = Field(
        default=2.0, description="Exponential retry backoff base"
    )
    retry_backoff_max_seconds: float = Field(
        default=30.0, description="Maximum retry backoff ceiling"
    )
    cancel_drain_timeout_seconds: float = Field(
        default=20.0, description="Worker cooperative shutdown window"
    )

    @staticmethod
    def normalize_domain(domain: str) -> str:
        """Normalize public domain aliases to the durable workflow-state key."""
        return {
            "ground_transport": "transport",
            "transit": "transport",
            "safety": "requirements",
            "visa": "requirements",
        }.get(domain.strip().lower(), domain.strip().lower())

    def timeout_for(self, domain: str) -> float:
        """Return a domain timeout, falling back to the legacy default."""
        normalized = self.normalize_domain(domain)
        if normalized == "synthesis":
            return self.synthesis_timeout_seconds
        configured = getattr(self, f"{normalized}_timeout_seconds", None)
        return configured if configured is not None else self.domain_timeout_seconds

    def max_attempts_for(self, domain: str) -> int:
        """Return the configured retry budget for a domain."""
        normalized = self.normalize_domain(domain)
        configured = getattr(self, f"{normalized}_max_attempts", None)
        return configured if configured is not None else self.max_domain_attempts

    def calculate_backoff(self, attempt_count: int) -> float:
        """Calculates exponential backoff delay with ceiling."""
        if attempt_count <= 0:
            return 0.0
        delay = self.retry_backoff_base_seconds * (2 ** (attempt_count - 1))
        return float(min(delay, self.retry_backoff_max_seconds))

    @classmethod
    def load(cls) -> "WorkflowSettings":
        return cls.load_from_env(prefix="WORKFLOW")
