"""
Tenant Provider Policy, Selection Strategy, and Policy Manager (Step 3).
"""

from enum import Enum

from pydantic import BaseModel, Field


class SelectionStrategy(str, Enum):
    """Selection strategy for provider ranking (Step 3)."""

    PRIORITY = "priority"
    BALANCED = "balanced"
    LATENCY_FIRST = "latency_first"
    QUALITY_FIRST = "quality_first"
    COST_MINIMIZED = "cost_minimized"


class TenantProviderPolicy(BaseModel):
    """Tenant-scoped provider governance policy (Step 3)."""

    tenant_id: str = "default"
    allowed_providers: list[str] = Field(
        default_factory=list,
        description="Explicit allowlist of provider_ids. If empty, all non-disallowed providers are eligible.",
    )
    disallowed_providers: list[str] = Field(
        default_factory=list,
        description="Explicit denylist of provider_ids that are blocked.",
    )
    pinned_provider_id: str | None = Field(
        default=None,
        description="Explicitly pinned provider_id for administrative or internal override.",
    )
    strategy: SelectionStrategy = Field(default=SelectionStrategy.PRIORITY)
    custom_priority_weights: dict[str, float] = Field(
        default_factory=dict,
        description="Map of provider_id -> priority weight float (higher float = higher rank).",
    )
    max_retries: int = Field(default=2, ge=0, le=5)
    require_healthy: bool = Field(default=True)
    allow_degraded: bool = Field(default=True)


class ProviderPolicyManager:
    """Manages tenant-specific provider policies with default fallback (Step 3)."""

    def __init__(self) -> None:
        self._tenant_policies: dict[str, TenantProviderPolicy] = {}
        self._default_policy = TenantProviderPolicy(tenant_id="default")

    def register_policy(self, policy: TenantProviderPolicy) -> None:
        """Register or update policy for a tenant."""
        self._tenant_policies[policy.tenant_id] = policy

    def get_policy(self, tenant_id: str = "default") -> TenantProviderPolicy:
        """Get policy for tenant, falling back to default policy if unconfigured."""
        if tenant_id in self._tenant_policies:
            return self._tenant_policies[tenant_id]
        policy = self._default_policy.model_copy()
        policy.tenant_id = tenant_id
        return policy

    def is_provider_allowed(self, provider_id: str, tenant_id: str = "default") -> bool:
        """Check if provider_id satisfies tenant allowlist/denylist rules."""
        policy = self.get_policy(tenant_id)
        if policy.disallowed_providers and provider_id in policy.disallowed_providers:
            return False
        if policy.allowed_providers and provider_id not in policy.allowed_providers:
            return False
        return True


global_policy_manager = ProviderPolicyManager()
