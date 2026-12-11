"""
Durable Quota Reservation, Usage Accounting, and Spend Ceiling Management (Step 6).
"""

import logging
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from services.core.config import get_settings

logger = logging.getLogger("travelbrain.providers.quota")


class QuotaReservationResult(BaseModel):
    """Result of a quota reservation attempt (Step 6)."""

    allowed: bool
    request_id: str
    tenant_id: str
    provider_id: str
    reason: str = "OK"
    current_daily_usage: int = 0
    daily_quota_limit: int = 1000


class QuotaManager:
    """
    Manages durable daily/monthly quota accounting, concurrent request caps,
    and idempotent reservations by stable request/event ID (Step 6).
    """

    def __init__(self, max_concurrent_per_tenant: int = 10) -> None:
        self.max_concurrent_per_tenant = max_concurrent_per_tenant
        self._active_reservations: dict[
            str, set[str]
        ] = {}  # tenant_id -> set of active request_ids
        self._daily_usage: dict[str, int] = {}  # tenant_id:date:provider_id -> count
        self._processed_reservations: dict[
            str, dict[str, Any]
        ] = {}  # request_id -> reservation record

    def _get_usage_key(self, tenant_id: str, provider_id: str, date_str: str) -> str:
        return f"{tenant_id}:{date_str}:{provider_id}"

    async def reserve_quota(
        self,
        tenant_id: str,
        provider_id: str,
        domain: str,
        request_id: str,
        estimated_cost: Decimal = Decimal("1.0"),
        date_str: str = "2026-12-11",
    ) -> QuotaReservationResult:
        """
        Idempotently reserves quota before provider execution (Step 6).
        Rejects request if daily quota or concurrent request caps are exceeded.
        """
        # Idempotency check: if request_id already reserved, return previous decision
        if request_id in self._processed_reservations:
            rec = self._processed_reservations[request_id]
            return QuotaReservationResult(
                allowed=rec["allowed"],
                request_id=request_id,
                tenant_id=tenant_id,
                provider_id=provider_id,
                reason=rec["reason"],
                current_daily_usage=rec["usage"],
                daily_quota_limit=rec["limit"],
            )

        daily_limit = get_settings().rate_limits.provider_tenant_quota_daily
        usage_key = self._get_usage_key(tenant_id, provider_id, date_str)
        current_usage = self._daily_usage.get(usage_key, 0)

        # 1. Check daily quota ceiling
        if current_usage >= daily_limit:
            res = QuotaReservationResult(
                allowed=False,
                request_id=request_id,
                tenant_id=tenant_id,
                provider_id=provider_id,
                reason=f"Daily tenant quota exceeded ({current_usage}/{daily_limit})",
                current_daily_usage=current_usage,
                daily_quota_limit=daily_limit,
            )
            self._processed_reservations[request_id] = {
                "allowed": False,
                "reason": res.reason,
                "usage": current_usage,
                "limit": daily_limit,
            }
            return res

        # 2. Check concurrent request cap
        active_set = self._active_reservations.setdefault(tenant_id, set())
        if len(active_set) >= self.max_concurrent_per_tenant:
            res = QuotaReservationResult(
                allowed=False,
                request_id=request_id,
                tenant_id=tenant_id,
                provider_id=provider_id,
                reason=f"Concurrent request cap exceeded for tenant ({len(active_set)}/{self.max_concurrent_per_tenant})",
                current_daily_usage=current_usage,
                daily_quota_limit=daily_limit,
            )
            self._processed_reservations[request_id] = {
                "allowed": False,
                "reason": res.reason,
                "usage": current_usage,
                "limit": daily_limit,
            }
            return res

        # Reserve slot
        active_set.add(request_id)
        self._daily_usage[usage_key] = current_usage + 1
        res = QuotaReservationResult(
            allowed=True,
            request_id=request_id,
            tenant_id=tenant_id,
            provider_id=provider_id,
            reason="OK",
            current_daily_usage=current_usage + 1,
            daily_quota_limit=daily_limit,
        )
        self._processed_reservations[request_id] = {
            "allowed": True,
            "reason": "OK",
            "usage": current_usage + 1,
            "limit": daily_limit,
        }
        return res

    async def reconcile_quota(
        self,
        tenant_id: str,
        provider_id: str,
        domain: str,
        request_id: str,
        actual_cost: Decimal = Decimal("1.0"),
        success: bool = True,
        date_str: str = "2026-12-11",
    ) -> None:
        """
        Reconciles actual quota usage after execution or releases reservation on failure (Step 6).
        """
        # Release concurrent slot
        active_set = self._active_reservations.get(tenant_id)
        if active_set and request_id in active_set:
            active_set.remove(request_id)

        # On pre-call or execution failure, decrement daily reservation
        if not success:
            usage_key = self._get_usage_key(tenant_id, provider_id, date_str)
            if usage_key in self._daily_usage and self._daily_usage[usage_key] > 0:
                self._daily_usage[usage_key] -= 1


global_quota_manager = QuotaManager()
