"""
Consolidated LLM and External-Provider Spend Reporting Surface (Phase 6 Step 4).
Consolidates spend across workflow, agent, task, and provider reporting surfaces,
including estimated costs and actual billed amounts where providers expose them.
"""

from pydantic import BaseModel, Field


class SpendBreakdownItem(BaseModel):
    """Detailed line item combining LLM model or external provider call cost data."""

    category: str = Field(description="Category: 'llm' or 'external_provider'")
    provider_id: str
    provider_name: str
    agent_or_domain: str
    task_or_operation: str
    trip_id: str | None = None
    attempt_id: str | None = None
    correlation_id: str | None = None
    calls: int = 0
    tokens: int = 0
    estimated_cost_usd: float = 0.0
    actual_billed_cost_usd: float = 0.0
    currency: str = "USD"
    has_actual_billed_amount: bool = False


class DimensionSpendSummary(BaseModel):
    """Aggregated metrics grouped by workflow, agent, task, or provider dimension."""

    dimension_name: str = Field(description="Dimension: 'workflow', 'agent', 'task', or 'provider'")
    key: str = Field(description="Dimension grouping key string")
    calls: int = 0
    tokens: int = 0
    llm_estimated_cost_usd: float = 0.0
    llm_actual_cost_usd: float = 0.0
    external_estimated_cost_usd: float = 0.0
    external_actual_cost_usd: float = 0.0
    total_estimated_cost_usd: float = 0.0
    total_actual_cost_usd: float = 0.0
    currency: str = "USD"


class ConsolidatedSpendReport(BaseModel):
    """Single workflow/agent/task/provider reporting surface for spend management."""

    tenant_id: str
    since_hours: int = 24
    trip_id: str | None = None
    attempt_id: str | None = None
    correlation_id: str | None = None

    total_calls: int = 0
    total_llm_calls: int = 0
    total_external_calls: int = 0
    total_tokens: int = 0

    total_estimated_cost_usd: float = 0.0
    total_actual_billed_cost_usd: float = 0.0

    llm_estimated_cost_usd: float = 0.0
    llm_actual_cost_usd: float = 0.0

    external_estimated_cost_usd: float = 0.0
    external_actual_cost_usd: float = 0.0

    currency: str = "USD"

    workflow_breakdown: list[DimensionSpendSummary] = Field(default_factory=list)
    agent_breakdown: list[DimensionSpendSummary] = Field(default_factory=list)
    task_breakdown: list[DimensionSpendSummary] = Field(default_factory=list)
    provider_breakdown: list[DimensionSpendSummary] = Field(default_factory=list)

    details: list[SpendBreakdownItem] = Field(default_factory=list)
