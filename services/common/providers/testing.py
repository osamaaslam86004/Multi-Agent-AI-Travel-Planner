"""
Test-support helpers for the provider platform.

The provider platform keeps several process-wide singletons (execution engine
circuit breakers, in-memory rate-limit windows and tenant policies). That state
is correct for production, but it leaks between tests: a few failing-provider
tests are enough to OPEN a circuit breaker for 30 seconds, after which every
later test that expects a live (non-degraded) provider result silently falls
through to the degraded fallback.

``reset_provider_runtime_state`` restores those singletons to a pristine state
so each test starts from a clean slate. It is never called from production code.
"""

from services.common.providers.execution import global_execution_engine
from services.common.providers.limits import global_rate_limiter
from services.common.providers.policy import global_policy_manager


def reset_provider_runtime_state() -> None:
    """Reset shared provider singletons (breakers, rate windows, tenant policies)."""
    global_execution_engine._breakers.clear()
    global_rate_limiter._in_memory_windows.clear()
    global_policy_manager._tenant_policies.clear()
