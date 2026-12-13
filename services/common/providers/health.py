"""
Provider Health Monitor, Lightweight Probes, Caching, and Cooldowns (Step 5).
"""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from services.common.providers.contracts import HealthProbeResult, HealthState
from services.common.providers.credentials import redact_secrets

logger = logging.getLogger("travelbrain.providers.health")


class ProviderHealthSnapshot(BaseModel):
    """Internal health snapshot for provider monitoring and diagnostics (Step 5)."""

    provider_id: str
    domain: str
    status: HealthState = Field(default=HealthState.UNKNOWN)
    capabilities: list[str] = Field(default_factory=list)
    last_checked_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    latency_ms: float = 0.0
    safe_reason: str = "OK"
    cooldown_expiry_at: str | None = None
    is_in_cooldown: bool = False


class ProviderHealthMonitor:
    """
    Caches health probes, prevents probe storms with per-provider locks,
    tracks cooldown expiries, and separates provider outages from process readiness (Step 5).
    """

    def __init__(
        self, cache_ttl_seconds: float = 30.0, cooldown_seconds: float = 60.0
    ) -> None:
        self.cache_ttl_seconds = cache_ttl_seconds
        self.cooldown_seconds = cooldown_seconds
        self._snapshots: dict[str, ProviderHealthSnapshot] = {}
        self._probe_timestamps: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, provider_id: str) -> asyncio.Lock:
        if provider_id not in self._locks:
            self._locks[provider_id] = asyncio.Lock()
        return self._locks[provider_id]

    def record_success(self, domain: str, provider_id: str) -> None:
        snap = ProviderHealthSnapshot(
            provider_id=provider_id,
            domain=domain,
            status=HealthState.HEALTHY,
            safe_reason="OK",
        )
        self._snapshots[provider_id] = snap

    def record_failure(self, domain: str, provider_id: str, reason: str = "") -> None:
        snap = ProviderHealthSnapshot(
            provider_id=provider_id,
            domain=domain,
            status=HealthState.DEGRADED,
            safe_reason=reason or "Failure recorded",
        )
        self._snapshots[provider_id] = snap

    def get_health_state(self, domain: str, provider_id: str) -> HealthState:
        snap = self._snapshots.get(provider_id)
        if snap:
            return snap.status
        return HealthState.UNKNOWN

    def is_in_cooldown(self, provider_id: str) -> bool:
        snap = self._snapshots.get(provider_id)
        if not snap or not snap.cooldown_expiry_at:
            return False
        try:
            expiry_dt = datetime.fromisoformat(snap.cooldown_expiry_at)
            if datetime.now(UTC) < expiry_dt:
                return True
        except Exception:  # noqa: BLE001, S110
            pass
        return False

    async def probe_health(
        self,
        adapter: Any,
        force: bool = False,
    ) -> ProviderHealthSnapshot:
        pid = getattr(adapter, "provider_id", "unknown")
        domain = getattr(adapter, "domain", "unknown")
        caps = getattr(adapter, "capabilities", [])
        now_ts = time.time()
        lock = self._get_lock(pid)
        async with lock:
            last_ts = self._probe_timestamps.get(pid, 0.0)
            if (
                not force
                and pid in self._snapshots
                and (now_ts - last_ts < self.cache_ttl_seconds)
            ):
                snap = self._snapshots[pid]
                snap.is_in_cooldown = self.is_in_cooldown(pid)
                return snap
            if not force and self.is_in_cooldown(pid):
                existing_snap = self._snapshots[pid]
                existing_snap.is_in_cooldown = True
                return existing_snap
            start_t = time.perf_counter()
            probe_st = HealthState.UNKNOWN
            safe_reason = "OK"
            latency = 0.0
            try:
                if hasattr(adapter, "health_check"):
                    res = await adapter.health_check()
                    if isinstance(res, HealthProbeResult):
                        probe_st = res.status
                        safe_reason = redact_secrets(res.diagnostic_code)
                        latency = res.latency_ms
                    elif isinstance(res, dict):
                        probe_st = HealthState(
                            res.get("status", HealthState.HEALTHY.value)
                        )
                        safe_reason = redact_secrets(res.get("diagnostic_code", "OK"))
                        latency = float(res.get("latency_ms", 0.0))
                elif hasattr(adapter, "validate_credentials"):
                    cred_res = await adapter.validate_credentials()
                    probe_st = (
                        HealthState.HEALTHY
                        if getattr(cred_res, "is_valid", bool(cred_res))
                        else HealthState.UNHEALTHY
                    )
                    safe_reason = (
                        "Credentials Valid"
                        if probe_st == HealthState.HEALTHY
                        else "Credentials Invalid"
                    )
            except Exception as exc:  # noqa: BLE001
                probe_st = HealthState.UNHEALTHY
                safe_reason = redact_secrets(f"Health probe error: {exc}")
                logger.warning(
                    f"Health probe failed for provider '{pid}': {safe_reason}"
                )
            if latency == 0.0:
                latency = (time.perf_counter() - start_t) * 1000.0
            cooldown_expiry = None
            in_cd = False
            if probe_st in (HealthState.UNHEALTHY, HealthState.DISABLED):
                expiry_dt = datetime.now(UTC) + timedelta(seconds=self.cooldown_seconds)
                cooldown_expiry = expiry_dt.isoformat()
                in_cd = True
            snap = ProviderHealthSnapshot(
                provider_id=pid,
                domain=domain,
                status=probe_st,
                capabilities=caps,
                last_checked_at=datetime.now(UTC).isoformat(),
                latency_ms=round(latency, 2),
                safe_reason=safe_reason,
                cooldown_expiry_at=cooldown_expiry,
                is_in_cooldown=in_cd,
            )
            self._snapshots[pid] = snap
            self._probe_timestamps[pid] = now_ts
            return snap

    def get_snapshot(self, provider_id: str) -> ProviderHealthSnapshot | None:
        snap = self._snapshots.get(provider_id)
        if snap:
            snap.is_in_cooldown = self.is_in_cooldown(provider_id)
        return snap

    def get_all_snapshots(self) -> dict[str, ProviderHealthSnapshot]:
        res = {}
        for pid, snap in self._snapshots.items():
            snap.is_in_cooldown = self.is_in_cooldown(pid)
            res[pid] = snap
        return res


HealthMonitor = ProviderHealthMonitor
global_health_monitor = ProviderHealthMonitor()
