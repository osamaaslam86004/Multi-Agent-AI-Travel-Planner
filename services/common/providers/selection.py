"""
Deterministic Provider Selection Engine, Diagnostics, and Pinning Authorization (Step 3).
"""

import logging
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import HealthState, ProviderContext
from services.common.providers.policy import (
    ProviderPolicyManager,
    SelectionStrategy,
    global_policy_manager,
)

logger = logging.getLogger("travelbrain.providers.selection")


class ExcludedReasonCode(str, Enum):
    """Reason codes for excluding provider adapters during selection (Step 3)."""

    DISABLED = "DISABLED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    CAPABILITY_UNSUPPORTED = "CAPABILITY_UNSUPPORTED"
    UNHEALTHY = "UNHEALTHY"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    TENANT_POLICY_DENIED = "TENANT_POLICY_DENIED"
    PINNING_UNAUTHORIZED = "PINNING_UNAUTHORIZED"
    REGION_UNSUPPORTED = "REGION_UNSUPPORTED"
    ALREADY_ATTEMPTED = "ALREADY_ATTEMPTED"


class SelectionDiagnostics(BaseModel):
    """Selection diagnostics with safe reason codes avoiding secret leakage (Step 3)."""

    domain: str
    operation: str
    region: str = "global"
    tenant_id: str = "default"
    evaluated_providers: list[str] = Field(default_factory=list)
    excluded_providers: dict[str, ExcludedReasonCode] = Field(default_factory=dict)
    selection_notes: list[str] = Field(default_factory=list)


class SelectionResult(BaseModel):
    """Result of provider selection resolution (Step 3)."""

    selected_adapter_id: str | None = None
    eligible_adapter_ids: list[str] = Field(default_factory=list)
    diagnostics: SelectionDiagnostics


class SelectionEngine:
    """Deterministic Provider Selection Engine (Step 3)."""

    def __init__(self, policy_manager: ProviderPolicyManager | None = None) -> None:
        self.policy_manager = policy_manager or global_policy_manager

    async def resolve_eligible_adapters(
        self,
        registry: Any,
        domain: str,
        operation: str,
        context: ProviderContext | None = None,
        region: str = "global",
        attempted_providers: set[str] | None = None,
    ) -> tuple[list[BaseProviderAdapter], SelectionDiagnostics]:
        """
        Resolves eligible providers by domain + operation + region + tenant policy (Step 3).
        Applies enable/disable, credentials, capability, health, rate limit, and priority.
        Returns ordered eligible adapters list + selection diagnostics.
        """
        ctx = context or ProviderContext(tenant_id="default")
        tenant_id = ctx.tenant_id
        policy = self.policy_manager.get_policy(tenant_id)
        cap_id = f"{domain}.{operation}" if "." not in operation else operation
        attempted = attempted_providers or set()

        diagnostics = SelectionDiagnostics(
            domain=domain,
            operation=operation,
            region=region,
            tenant_id=tenant_id,
        )

        all_adapters = registry.list_adapters(domain)
        candidate_adapters: list[
            tuple[BaseProviderAdapter, float, float]
        ] = []  # (adapter, latency_ms, health_weight)

        # Check explicit pinning requested in context or policy
        requested_pin = (
            ctx.policy_snapshot.get("pinned_provider_id") or policy.pinned_provider_id
        )
        authorized_pinning = bool(
            ctx.policy_snapshot.get("allow_pinning")
        ) or ctx.user_id in ("admin", "system")

        active_pinned_id: str | None = None
        if requested_pin:
            if not authorized_pinning:
                diagnostics.excluded_providers[requested_pin] = (
                    ExcludedReasonCode.PINNING_UNAUTHORIZED
                )
                diagnostics.selection_notes.append(
                    f"Pinning requested for '{requested_pin}' but user context lacks pinning authorization."
                )
            else:
                active_pinned_id = requested_pin

        for adapter in all_adapters:
            pid = adapter.provider_id
            diagnostics.evaluated_providers.append(pid)

            # 1. Check if already attempted in current execution (prevent loops)
            if pid in attempted:
                diagnostics.excluded_providers[pid] = (
                    ExcludedReasonCode.ALREADY_ATTEMPTED
                )
                continue

            # 2. Check feature flag / enablement
            if not registry.is_enabled(domain, pid, tenant_id):
                diagnostics.excluded_providers[pid] = ExcludedReasonCode.DISABLED
                continue

            # 3. Check capability support
            if not adapter.supports_capability(cap_id):
                diagnostics.excluded_providers[pid] = (
                    ExcludedReasonCode.CAPABILITY_UNSUPPORTED
                )
                continue

            # 4. Check region support
            caps = adapter.get_capabilities()
            cap_meta = caps.get(cap_id) or caps.get(f"{domain}.search")
            if cap_meta and region != "global":
                if (
                    "global" not in cap_meta.supported_regions
                    and region not in cap_meta.supported_regions
                ):
                    diagnostics.excluded_providers[pid] = (
                        ExcludedReasonCode.REGION_UNSUPPORTED
                    )
                    continue

            # 5. Check tenant policy allowlist/denylist
            if not self.policy_manager.is_provider_allowed(pid, tenant_id):
                diagnostics.excluded_providers[pid] = (
                    ExcludedReasonCode.TENANT_POLICY_DENIED
                )
                continue

            # 6. Check credential validity
            try:
                cred_res = await adapter.validate_credentials()
                if not cred_res.is_valid:
                    diagnostics.excluded_providers[pid] = (
                        ExcludedReasonCode.INVALID_CREDENTIALS
                    )
                    continue
            except Exception as exc:  # noqa: BLE001
                logger.debug("Credential validation error for '%s': %s", pid, exc)
                diagnostics.excluded_providers[pid] = (
                    ExcludedReasonCode.INVALID_CREDENTIALS
                )
                continue

            # 7. Check health probe
            health_weight = 0.0
            latency_ms = 0.0
            try:
                health_res = await adapter.health_check()
                latency_ms = health_res.latency_ms
                if (
                    health_res.status == HealthState.UNHEALTHY
                    and policy.require_healthy
                ):
                    diagnostics.excluded_providers[pid] = ExcludedReasonCode.UNHEALTHY
                    continue
                elif health_res.status == HealthState.DEGRADED:
                    if not policy.allow_degraded:
                        diagnostics.excluded_providers[pid] = (
                            ExcludedReasonCode.UNHEALTHY
                        )
                        continue
                    health_weight = 10.0  # Penalty for degraded status
            except Exception as exc:  # noqa: BLE001
                logger.debug("Health probe error for '%s': %s", pid, exc)
                if policy.require_healthy:
                    diagnostics.excluded_providers[pid] = ExcludedReasonCode.UNHEALTHY
                    continue

            # 8. Check rate limit
            allowed, _ = await registry.check_rate_limit(domain, pid, tenant_id)
            if not allowed:
                diagnostics.excluded_providers[pid] = ExcludedReasonCode.RATE_LIMITED
                continue

            candidate_adapters.append((adapter, latency_ms, health_weight))

        # Sort candidate adapters deterministically
        def _sort_key(
            item: tuple[BaseProviderAdapter, float, float],
        ) -> tuple[int, float, float, float, str]:
            adp, lat, h_weight = item
            p_id = adp.provider_id

            # Pinning weight: 0 if pinned, 1 otherwise
            is_pinned_val = 0 if (active_pinned_id and p_id == active_pinned_id) else 1

            # Priority weight from policy (higher float -> earlier in sort -> negative for ascending sort)
            p_weight = -policy.custom_priority_weights.get(p_id, 100.0)

            if policy.strategy == SelectionStrategy.LATENCY_FIRST:
                return (is_pinned_val, lat, h_weight, p_weight, p_id)

            return (is_pinned_val, p_weight, h_weight, lat, p_id)

        candidate_adapters.sort(key=_sort_key)
        ordered_adapters = [adp for adp, _, _ in candidate_adapters]

        if ordered_adapters:
            diagnostics.selection_notes.append(
                f"Resolved {len(ordered_adapters)} eligible adapter(s). Selected primary: '{ordered_adapters[0].provider_id}'."
            )
        else:
            diagnostics.selection_notes.append(
                "No eligible provider adapter found matching criteria."
            )

        return ordered_adapters, diagnostics


global_selection_engine = SelectionEngine()
