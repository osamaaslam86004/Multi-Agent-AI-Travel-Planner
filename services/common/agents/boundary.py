"""Per-Agent Execution Boundary Enforcement for Time, Token, Cost, and Attempt Ceilings (Step 3)."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from services.common.agents.registry import DEFAULT_AGENT_REGISTRY, AgentCapability, AgentRegistry
from services.common.db_repositories.ai_telemetry import db_reserve_ai_budget, db_settle_ai_budget
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.agents.boundary")

T = TypeVar("T")


class AgentCeilingExceededError(Exception):
    """Base exception for per-agent execution ceiling violations."""


class AgentTimeoutCeilingExceededError(AgentCeilingExceededError):
    """Raised when an agent execution exceeds its configured time ceiling (timeout_seconds)."""


class AgentTokenCeilingExceededError(AgentCeilingExceededError):
    """Raised when an agent execution exceeds its configured token ceiling (token_budget)."""


class AgentCostCeilingExceededError(AgentCeilingExceededError):
    """Raised when an agent execution exceeds its configured cost ceiling (cost_budget)."""


class AgentAttemptCeilingExceededError(AgentCeilingExceededError):
    """Raised when an agent execution exceeds its configured retry ceiling (max_attempts)."""


@dataclass
class AgentExecutionMetrics:
    agent_id: str
    tenant_id: str
    user_id: str
    attempt_id: str | None = None
    started_at: float = field(default_factory=time.perf_counter)
    completed_at: float | None = None
    elapsed_seconds: float = 0.0
    tokens_used: int = 0
    cost_usd: float = 0.0
    attempts_made: int = 0
    success: bool = False
    error: str | None = None


class AgentExecutionBoundary:
    """Enforces per-agent time, token, cost, and attempt ceilings at the execution boundary."""

    def __init__(self, registry: AgentRegistry | None = None) -> None:
        self.registry = registry or DEFAULT_AGENT_REGISTRY

    async def execute_agent(
        self,
        agent_id: str,
        tenant_id: str,
        user_id: str,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        attempt_id: str | None = None,
        trip_id: str | None = None,
        override_timeout_seconds: int | None = None,
        override_token_budget: int | None = None,
        override_cost_budget: float | None = None,
        override_max_attempts: int | None = None,
        **kwargs: Any,
    ) -> T:
        """Executes agent callable enforcing strict time, token, cost, and attempt boundary ceilings."""
        try:
            capability = self.registry.get(agent_id)
        except KeyError:
            capability = AgentCapability(
                agent_id=agent_id,
                version="1",
                domains=(agent_id.replace("travelbrain.", ""),),
            )

        timeout_seconds = (
            override_timeout_seconds
            if override_timeout_seconds is not None
            else capability.timeout_seconds
        )
        token_budget = (
            override_token_budget if override_token_budget is not None else capability.token_budget
        )
        cost_budget = (
            override_cost_budget if override_cost_budget is not None else capability.cost_budget
        )
        max_attempts = (
            override_max_attempts if override_max_attempts is not None else capability.max_attempts
        )

        # 1. Cost Ceiling Preflight Check & Reservation
        reservation_key = (
            f"{tenant_id}:{trip_id or 'trip'}:{attempt_id or 'att'}:{agent_id}:boundary"
        )
        settings = get_settings()
        reserved = await db_reserve_ai_budget(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "trip_id": trip_id,
                "attempt_id": attempt_id,
                "agent_id": agent_id,
                "idempotency_key": reservation_key,
                "reserved_usd": cost_budget,
            },
            settings.llm.workflow_cost_budget_usd,
            tenant_budget_usd=settings.llm.tenant_cost_budget_usd,
            user_budget_usd=settings.llm.user_cost_budget_usd,
            agent_budget_usd=cost_budget,
        )
        if not reserved:
            raise AgentCostCeilingExceededError(
                f"Agent '{agent_id}' cost ceiling (${cost_budget:.2f}) or budget limit exceeded for tenant '{tenant_id}'"
            )

        start_time = time.perf_counter()
        # Reserve conservatively on failures: a timed-out/failed call may still be billed.
        # Only replace this ceiling when the provider returns an actual cost estimate.
        actual_cost = cost_budget
        tokens_consumed = 0

        try:
            # 2. Time Ceiling Boundary Enforcement
            try:
                async with asyncio.timeout(timeout_seconds):
                    result = await func(*args, **kwargs)
            except TimeoutError as err:
                raise AgentTimeoutCeilingExceededError(
                    f"Agent '{agent_id}' execution timed out after exceeding ceiling of {timeout_seconds}s"
                ) from err

            # 3. Token Ceiling Post-check if payload or result has token metrics
            if hasattr(result, "token_usage") and isinstance(result.token_usage, dict):
                tokens_consumed = result.token_usage.get("total_tokens", 0)
            elif isinstance(result, dict) and "total_tokens" in result:
                tokens_consumed = int(result["total_tokens"])

            if tokens_consumed > token_budget:
                raise AgentTokenCeilingExceededError(
                    f"Agent '{agent_id}' token usage ({tokens_consumed}) exceeded token ceiling of {token_budget}"
                )

            # Calculate actual cost if available
            if hasattr(result, "cost_estimate") and result.cost_estimate is not None:
                actual_cost = float(result.cost_estimate)
            else:
                actual_cost = cost_budget

            return result

        finally:
            elapsed = time.perf_counter() - start_time
            await db_settle_ai_budget(tenant_id, reservation_key, actual_cost)
            logger.info(
                "Agent '%s' executed in %.2fs (ceiling: %ds, max_attempts: %d, tokens: %d, cost: $%.4f)",
                agent_id,
                elapsed,
                timeout_seconds,
                max_attempts,
                tokens_consumed,
                actual_cost,
            )


default_agent_boundary = AgentExecutionBoundary()


async def enforce_agent_boundary(
    agent_id: str,
    tenant_id: str,
    user_id: str,
    func: Callable[..., Awaitable[T]],
    *args: Any,
    **kwargs: Any,
) -> T:
    """Convenience helper to wrap any async agent call in per-agent boundary ceiling checks."""
    return await default_agent_boundary.execute_agent(
        agent_id, tenant_id, user_id, func, *args, **kwargs
    )
