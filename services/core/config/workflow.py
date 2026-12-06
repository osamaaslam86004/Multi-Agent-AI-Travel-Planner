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
        default=3, description="Maximum attempts per domain"
    )
    retry_backoff_base_seconds: float = Field(
        default=2.0, description="Exponential retry backoff base"
    )
    retry_backoff_max_seconds: float = Field(
        default=30.0, description="Maximum retry backoff ceiling"
    )
    cancel_drain_timeout_seconds: float = Field(
        default=20.0, description="Worker cooperative shutdown window"
    )

    def calculate_backoff(self, attempt_count: int) -> float:
        """Calculates exponential backoff delay with ceiling."""
        if attempt_count <= 0:
            return 0.0
        delay = self.retry_backoff_base_seconds * (2 ** (attempt_count - 1))
        return min(delay, self.retry_backoff_max_seconds)

    @classmethod
    def load(cls) -> "WorkflowSettings":
        return cls.load_from_env(prefix="WORKFLOW")
