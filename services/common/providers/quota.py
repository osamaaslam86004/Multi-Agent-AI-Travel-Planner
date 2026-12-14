"""Tenant-isolated, idempotent provider quota reservations.

This process-local manager is an enforcement aid for tests and short-lived
workers. Production deployments should pair it with the durable usage ledger;
Redis counters are never treated as the monthly billing authority.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from services.core.config import get_settings

logger = logging.getLogger("travelbrain.providers.quota")


class QuotaReservationResult(BaseModel):
    """Result of a quota reservation attempt."""

    allowed: bool
    request_id: str
    tenant_id: str
    provider_id: str
    reason: str = "OK"
    current_daily_usage: int = 0
    daily_quota_limit: int = 1000


class QuotaManager:
    """Idempotent daily reservations with atomic in-process concurrency control."""

    def __init__(self, max_concurrent_per_tenant: int = 10) -> None:
        if max_concurrent_per_tenant < 1:
            raise ValueError("max_concurrent_per_tenant must be positive")
        self.max_concurrent_per_tenant = max_concurrent_per_tenant
        self._active_reservations: dict[str, set[tuple[str, str]]] = {}
        self._daily_usage: dict[str, int] = {}
        self._processed_reservations: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._guard = asyncio.Lock()

    def _get_usage_key(self, tenant_id: str, provider_id: str, date_str: str) -> str:
        return f"{tenant_id}:{date_str}:{provider_id}"

    @staticmethod
    def _today(date_str: str | None) -> str:
        return date_str or datetime.now(UTC).date().isoformat()

    async def reserve_quota(
        self,
        tenant_id: str,
        provider_id: str,
        domain: str,
        request_id: str,
        estimated_cost: Decimal = Decimal("1.0"),
        date_str: str | None = None,
    ) -> QuotaReservationResult:
        """Reserve one daily request slot; duplicate IDs return the original result."""
        if not tenant_id or not provider_id or not request_id:
            raise ValueError("tenant_id, provider_id and request_id are required")
        del domain, estimated_cost  # reserved for future spend-based quota policies
        day = self._today(date_str)
        reservation_key = (tenant_id, provider_id, request_id)
        usage_key = self._get_usage_key(tenant_id, provider_id, day)
        async with self._guard:
            previous = self._processed_reservations.get(reservation_key)
            if previous is not None:
                return QuotaReservationResult(
                    allowed=previous["allowed"],
                    request_id=request_id,
                    tenant_id=tenant_id,
                    provider_id=provider_id,
                    reason=previous["reason"],
                    current_daily_usage=previous["usage"],
                    daily_quota_limit=previous["limit"],
                )

            daily_limit = get_settings().rate_limits.provider_tenant_quota_daily
            current_usage = self._daily_usage.get(usage_key, 0)
            active_set = self._active_reservations.setdefault(tenant_id, set())
            if current_usage >= daily_limit:
                allowed = False
                reason = f"Daily tenant quota exceeded ({current_usage}/{daily_limit})"
            elif len(active_set) >= self.max_concurrent_per_tenant:
                allowed = False
                reason = (
                    "Concurrent request cap exceeded for tenant "
                    f"({len(active_set)}/{self.max_concurrent_per_tenant})"
                )
            else:
                allowed = True
                reason = "OK"
                active_set.add((provider_id, request_id))
                current_usage += 1
                self._daily_usage[usage_key] = current_usage

            result = QuotaReservationResult(
                allowed=allowed,
                request_id=request_id,
                tenant_id=tenant_id,
                provider_id=provider_id,
                reason=reason,
                current_daily_usage=current_usage,
                daily_quota_limit=daily_limit,
            )
            self._processed_reservations[reservation_key] = {
                "allowed": allowed,
                "reason": reason,
                "usage": current_usage,
                "limit": daily_limit,
                "usage_key": usage_key,
                "date_str": day,
            }
            return result

    async def reconcile_quota(
        self,
        tenant_id: str,
        provider_id: str,
        domain: str,
        request_id: str,
        actual_cost: Decimal = Decimal("1.0"),
        success: bool = True,
        date_str: str | None = None,
    ) -> None:
        """Release concurrency reservation and refund daily usage on failed calls."""
        del domain, actual_cost
        reservation_key = (tenant_id, provider_id, request_id)
        async with self._guard:
            active_set = self._active_reservations.get(tenant_id)
            if active_set:
                active_set.discard((provider_id, request_id))
                if not active_set:
                    self._active_reservations.pop(tenant_id, None)
            record = self._processed_reservations.get(reservation_key)
            if (
                not success
                and record
                and record["allowed"]
                and not record.get("refunded")
            ):
                usage_key = record.get("usage_key") or self._get_usage_key(
                    tenant_id, provider_id, self._today(date_str)
                )
                self._daily_usage[usage_key] = max(
                    0, self._daily_usage.get(usage_key, 0) - 1
                )
                record["refunded"] = True
                record["allowed"] = False
                record["reason"] = "Reservation released after failed provider call"


global_quota_manager = QuotaManager()
