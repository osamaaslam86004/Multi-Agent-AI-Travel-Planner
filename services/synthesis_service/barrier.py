"""Scatter-Gather Barrier State Machine for Synthesis Service.
State Transitions: GATHERING -> SYNTHESIZING -> DONE (or CANCELLED).
Uses atomic Lua claims, deadline ZSET tracking, and Janitor-driven partial synthesis on expiration.
"""

import logging
import time
from typing import Any

from services.core.config import get_settings

logger = logging.getLogger("travelbrain.barrier")
CLAIM_BARRIER_LUA = """
local barrier_key = KEYS[1]
local deadline_zset = KEYS[2]
local cid = ARGV[1]
local status = redis.call('HGET', barrier_key, 'status')
if status == 'SYNTHESIZING' or status == 'DONE' or status == 'CANCELLED' then
    return 0
end
local query = redis.call('HGET', barrier_key, 'user_query')
if not query or query == '' then
    return 0
end
local req_doms_raw = redis.call('HGET', barrier_key, 'requested_domains')
local req_doms = {}
if req_doms_raw and req_doms_raw ~= '' then
    for dom in string.gmatch(req_doms_raw, '([^,]+)') do
        table.insert(req_doms, dom)
    end
else
    req_doms = {'flight', 'hotel', 'weather'}
end
local force_partial = ARGV[2]
local has_all = 1
for i, dom in ipairs(req_doms) do
    local key_check = dom .. '_results'
    if redis.call('HEXISTS', barrier_key, key_check) == 0 then
        has_all = 0
        break
    end
end
if has_all == 1 or force_partial == 'true' then
    redis.call('HSET', barrier_key, 'status', 'SYNTHESIZING')
    redis.call('HSET', barrier_key, 'synthesis_started_at', tostring(ARGV[3]))
    return 1
end
return 0
"""
CANCEL_BARRIER_LUA = """
local barrier_key = KEYS[1]
local deadline_zset = KEYS[2]
local member = ARGV[1]
local now_str = ARGV[2]
local reason = ARGV[3]
local status = redis.call('HGET', barrier_key, 'status')
if status == 'DONE' then
    return 'DONE'
end
redis.call('HSET', barrier_key, 'status', 'CANCELLED')
redis.call('HSET', barrier_key, 'cancelled_at', now_str)
if reason and reason ~= '' then
    redis.call('HSET', barrier_key, 'cancel_reason', reason)
end
redis.call('ZREM', deadline_zset, member)
return 'CANCELLED'
"""


class BarrierStateMachine:
    """Scatter-Gather state machine orchestrating multi-agent synchronization
    with deadline timeouts and partial degradation support.
    """

    def __init__(self, redis_client: Any, default_deadline_seconds: float = 15.0):
        self.redis = redis_client
        self.deadline_seconds = default_deadline_seconds
        self.deadline_zset = "barrier:deadlines"

    @staticmethod
    def _barrier_key(correlation_id: str, tenant_id: str) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("Barrier operations require a non-empty tenant_id")
        return f"tenant:{tenant_id.strip()}:barrier:{correlation_id}"

    @staticmethod
    def _deadline_member(correlation_id: str, tenant_id: str) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError(
                "Barrier deadline operations require a non-empty tenant_id"
            )
        return f"{tenant_id.strip()}:{correlation_id}"

    async def init_barrier(
        self,
        correlation_id: str,
        user_query: str,
        tenant_id: str,
        user_id: str = "guest",
        deadline_seconds: float | None = None,
        trip_id: str | None = None,
        workflow_mode: str | None = None,
        target_day: int | None = None,
        target_section: str | None = None,
        preserve_user_edits: bool | None = None,
        expected_version_number: int | None = None,
        requested_domains: str | list[str] | None = None,
        attempt_id: str | None = None,
    ) -> None:
        """Initialize barrier hash idempotently and register deadline score in ZSET."""
        if not self.redis:
            return
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        existing_status = await self.redis.hget(barrier_key, "status")
        if existing_status in ("DONE", "SYNTHESIZING", "CANCELLED"):
            return
        timeout = deadline_seconds or self.deadline_seconds
        deadline_ts = time.time() + timeout
        created = await self.redis.hsetnx(barrier_key, "status", "GATHERING")
        if not created and existing_status == "GATHERING":
            return
        mapping: dict[str, Any] = {
            "user_query": user_query,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "created_at": str(time.time()),
            "deadline_ts": str(deadline_ts),
        }
        if trip_id:
            mapping["trip_id"] = trip_id
        if attempt_id:
            mapping["attempt_id"] = attempt_id
        if workflow_mode:
            mapping["workflow_mode"] = workflow_mode
        if target_day is not None:
            mapping["target_day"] = str(target_day)
        if target_section:
            mapping["target_section"] = target_section
        if preserve_user_edits is not None:
            mapping["preserve_user_edits"] = str(preserve_user_edits).lower()
        if expected_version_number is not None:
            mapping["expected_version_number"] = str(expected_version_number)
        if requested_domains:
            if isinstance(requested_domains, list):
                mapping["requested_domains"] = ",".join(requested_domains)
            else:
                mapping["requested_domains"] = str(requested_domains)
        await self.redis.hset(barrier_key, mapping=mapping)
        await self.redis.expire(barrier_key, 3600)
        await self.redis.zadd(
            self.deadline_zset,
            {self._deadline_member(correlation_id, tenant_id): deadline_ts},
        )

    async def record_agent_result(
        self,
        correlation_id: str,
        domain: str,
        results: str,
        source: str = "unknown",
        degraded: bool = False,
        *,
        tenant_id: str,
        provider_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Records agent output into barrier hash."""
        if not self.redis:
            return
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        mapping = {
            f"{domain}_results": results,
            f"{domain}_source": source,
            f"{domain}_degraded": str(degraded).lower(),
        }
        if provider_metadata:
            import json

            mapping[f"{domain}_metadata"] = json.dumps(
                provider_metadata, separators=(",", ":")
            )
        await self.redis.hset(barrier_key, mapping=mapping)
        await self.redis.expire(barrier_key, 3600)

    async def try_claim_synthesis(
        self,
        correlation_id: str,
        force_partial: bool = False,
        *,
        tenant_id: str,
    ) -> bool:
        """Atomically transition state from GATHERING -> SYNTHESIZING via Lua script.
        Returns True if claim succeeded.
        """
        if not self.redis:
            return True
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        now_str = str(time.time())
        force_str = "true" if force_partial else "false"
        res = await self.redis.eval(
            CLAIM_BARRIER_LUA,
            2,
            barrier_key,
            self.deadline_zset,
            self._deadline_member(correlation_id, tenant_id),
            force_str,
            now_str,
        )
        return bool(res == 1)

    async def get_barrier_data(
        self, correlation_id: str, tenant_id: str
    ) -> dict[str, str]:
        """Returns full barrier state data."""
        if not self.redis:
            return {}
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        result = await self.redis.hgetall(barrier_key)
        return {str(key): str(value) for key, value in result.items()}

    async def check_expired_barriers(self) -> list[tuple[str, str]]:
        """Janitor scan: finds barriers whose deadline_ts score <= current_time,
        marks missing agent domains as degraded, and returns list of (tenant_id, correlation_id) ready for synthesis.
        Also recovers stale SYNTHESIZING barriers after the configured durable stale-workflow threshold.
        """
        if not self.redis:
            return []
        now = time.time()
        expired_members = await self.redis.zrangebyscore(
            self.deadline_zset, min=0, max=now
        )
        ready_for_synthesis: list[tuple[str, str]] = []
        for member in expired_members:
            if ":" not in member:
                await self.redis.zrem(self.deadline_zset, member)
                logger.error("Discarding unscoped legacy barrier deadline member")
                continue
            tenant_id, cid = member.split(":", 1)
            if not tenant_id or not cid:
                await self.redis.zrem(self.deadline_zset, member)
                continue
            barrier_key = self._barrier_key(cid, tenant_id)
            data = await self.redis.hgetall(barrier_key)
            if not data:
                await self.redis.zrem(self.deadline_zset, member)
                continue
            status = data.get("status")
            if status == "SYNTHESIZING":
                started = float(data.get("synthesis_started_at") or 0)
                stale_after = float(get_settings().workflow.stale_workflow_seconds)
                if now - started > stale_after:
                    await self.redis.hset(barrier_key, "status", "GATHERING")
                    status = "GATHERING"
                else:
                    continue
            if status != "GATHERING":
                await self.redis.zrem(self.deadline_zset, member)
                continue
            req_doms_raw = data.get("requested_domains")
            if req_doms_raw:
                domains_to_check = [
                    d.strip() for d in req_doms_raw.split(",") if d.strip()
                ]
            else:
                domains_to_check = ["flight", "hotel", "weather"]
            updates = {}
            for dom in domains_to_check:
                field = f"{dom}_results"
                if field not in data:
                    updates[field] = (
                        f"{dom.capitalize()} data unavailable (deadline timeout)."
                    )
                    updates[f"{dom}_degraded"] = "true"
                    updates[f"{dom}_source"] = "timeout_fallback"
            if updates:
                await self.redis.hset(barrier_key, mapping=updates)
            claimed = await self.try_claim_synthesis(
                cid, force_partial=True, tenant_id=tenant_id
            )
            if claimed:
                logger.warning(
                    f"Janitor triggered partial synthesis for timed-out trip '{cid}'"
                )
                ready_for_synthesis.append((tenant_id, cid))
        return ready_for_synthesis

    async def mark_done(self, correlation_id: str, tenant_id: str) -> None:
        """Marks barrier status as DONE and cleans up deadline ZSET."""
        if not self.redis:
            return
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        await self.redis.hset(barrier_key, "status", "DONE")
        await self.redis.zrem(
            self.deadline_zset, self._deadline_member(correlation_id, tenant_id)
        )
        await self.redis.expire(barrier_key, 86400)

    async def cancel_barrier(
        self, correlation_id: str, tenant_id: str, reason: str | None = None
    ) -> str:
        return await self.cancel(correlation_id, tenant_id, reason)

    async def cancel(
        self, correlation_id: str, tenant_id: str, reason: str | None = None
    ) -> str:
        """Atomically cancels barrier state via Lua script."""
        if not self.redis:
            return "CANCELLED"
        barrier_key = self._barrier_key(correlation_id, tenant_id)
        now_str = str(time.time())
        res = await self.redis.eval(
            CANCEL_BARRIER_LUA,
            2,
            barrier_key,
            self.deadline_zset,
            self._deadline_member(correlation_id, tenant_id),
            now_str,
            reason or "",
        )
        return str(res)
