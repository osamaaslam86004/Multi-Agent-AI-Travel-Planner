"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from typing import Any

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


async def db_reserve_ai_budget(
    reservation: dict[str, Any],
    budget_usd: float,
    *,
    tenant_budget_usd: float | None = None,
    user_budget_usd: float | None = None,
    agent_budget_usd: float | None = None,
) -> bool:
    """Atomically reserve workflow/agent inference budget under tenant RLS."""
    tenant = reservation["tenant_id"]
    key = reservation["idempotency_key"]
    amount = max(0.0, float(reservation["reserved_usd"]))
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (tenant,)
                    )
                    await cur.execute(
                        "SELECT 1 FROM llm_budget_reservations WHERE tenant_id=%s AND idempotency_key=%s",
                        (tenant, key),
                    )
                    if await cur.fetchone():
                        return False  # duplicate reservation: never issue another billed call
                    await cur.execute(
                        "SELECT COALESCE(SUM(COALESCE(settled_usd,reserved_usd)),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE user_id=%s),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE attempt_id=%s),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE agent_id=%s),0) FROM llm_budget_reservations WHERE tenant_id=%s AND created_at >= NOW() - INTERVAL '1 day'",
                        (
                            reservation["user_id"],
                            reservation.get("attempt_id"),
                            reservation["agent_id"],
                            tenant,
                        ),
                    )
                    tenant_sum, user_sum, workflow_sum, agent_sum = map(float, await cur.fetchone())
                    if (
                        workflow_sum + amount > budget_usd
                        or tenant_sum + amount
                        > (tenant_budget_usd if tenant_budget_usd is not None else budget_usd)
                        or user_sum + amount
                        > (user_budget_usd if user_budget_usd is not None else budget_usd)
                        or agent_sum + amount
                        > (agent_budget_usd if agent_budget_usd is not None else budget_usd)
                    ):
                        return False
                    await cur.execute(
                        "INSERT INTO llm_budget_reservations (reservation_id, tenant_id, user_id, trip_id, attempt_id, agent_id, idempotency_key, reserved_usd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            reservation.get("reservation_id") or f"res_{uuid.uuid4().hex[:16]}",
                            tenant,
                            reservation["user_id"],
                            reservation.get("trip_id"),
                            reservation.get("attempt_id"),
                            reservation["agent_id"],
                            key,
                            amount,
                        ),
                    )
                    return True

    def spend(record: dict[str, Any]) -> float:
        return float(
            record["settled_usd"]
            if record.get("settled_usd") is not None
            else record["reserved_usd"]
        )

    current = sum(
        spend(r)
        for r in _in_memory_db.setdefault("llm_budget_reservations", [])
        if r.get("tenant_id") == tenant and r.get("attempt_id") == reservation.get("attempt_id")
    )
    records = _in_memory_db["llm_budget_reservations"]
    if any(r.get("tenant_id") == tenant and r.get("idempotency_key") == key for r in records):
        return False
    tenant_sum = sum(spend(r) for r in records if r.get("tenant_id") == tenant)
    user_sum = sum(
        spend(r)
        for r in records
        if r.get("tenant_id") == tenant and r.get("user_id") == reservation["user_id"]
    )
    agent_sum = sum(
        spend(r)
        for r in records
        if r.get("tenant_id") == tenant and r.get("agent_id") == reservation["agent_id"]
    )
    if (
        current + amount > budget_usd
        or tenant_sum + amount > (tenant_budget_usd or budget_usd)
        or user_sum + amount > (user_budget_usd or budget_usd)
        or agent_sum + amount > (agent_budget_usd or budget_usd)
    ):
        return False
    records.append({**reservation, "reserved_usd": amount, "status": "RESERVED"})
    return True


async def db_settle_ai_budget(tenant_id: str, idempotency_key: str, actual_usd: float) -> None:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE llm_budget_reservations SET settled_usd=%s, status='SETTLED', settled_at=NOW() WHERE tenant_id=%s AND idempotency_key=%s",
                        (max(0.0, actual_usd), tenant_id, idempotency_key),
                    )
                return
    for record in _in_memory_db.setdefault("llm_budget_reservations", []):
        if (
            record.get("tenant_id") == tenant_id
            and record.get("idempotency_key") == idempotency_key
        ):
            record.update(settled_usd=max(0.0, actual_usd), status="SETTLED")
            return


async def db_get_ai_budget_remaining(
    tenant_id: str,
    user_id: str,
    attempt_id: str,
    workflow_limit: float,
    tenant_limit: float,
    user_limit: float,
) -> dict[str, float]:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE attempt_id=%s),0),
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)),0),
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE user_id=%s),0)
                        FROM llm_budget_reservations WHERE tenant_id=%s AND created_at >= NOW() - INTERVAL '1 day'""",
                        (attempt_id, user_id, tenant_id),
                    )
                    workflow_used, tenant_used, user_used = map(float, await cur.fetchone())
                    return {
                        "workflow": max(0, workflow_limit - workflow_used),
                        "tenant": max(0, tenant_limit - tenant_used),
                        "user": max(0, user_limit - user_used),
                    }
    records = _in_memory_db.setdefault("llm_budget_reservations", [])
    active = [r for r in records if r.get("tenant_id") == tenant_id]
    workflow_used = sum(
        float(r.get("settled_usd", r.get("reserved_usd", 0)))
        for r in active
        if r.get("attempt_id") == attempt_id
    )
    tenant_used = sum(float(r.get("settled_usd", r.get("reserved_usd", 0))) for r in active)
    user_used = sum(
        float(r.get("settled_usd", r.get("reserved_usd", 0)))
        for r in active
        if r.get("user_id") == user_id
    )
    return {
        "workflow": max(0, workflow_limit - workflow_used),
        "tenant": max(0, tenant_limit - tenant_used),
        "user": max(0, user_limit - user_used),
    }


async def db_get_ai_cost_report(tenant_id: str, *, since_hours: int = 24) -> dict[str, Any]:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=True) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT provider, model, agent_name, task_name,
                        COUNT(*), COALESCE(SUM(total_tokens),0), COALESCE(SUM(cost_estimate),0),
                        COALESCE(AVG(latency_ms),0), COUNT(*) FILTER (WHERE cache_status='prompt_prefix_hit'),
                        AVG(cache_age_seconds), MAX(cache_ttl_seconds), COUNT(*) FILTER (WHERE cache_status='bypass')
                        FROM llm_usage WHERE tenant_id=%s AND created_at >= NOW()-(%s * INTERVAL '1 hour')
                        GROUP BY provider,model,agent_name,task_name ORDER BY SUM(cost_estimate) DESC""",
                        (tenant_id, max(1, min(8760, since_hours))),
                    )
                    rows = await cur.fetchall()
                    db_groups = [
                        {
                            "provider": r[0],
                            "model": r[1],
                            "agent": r[2],
                            "task": r[3],
                            "calls": r[4],
                            "tokens": r[5],
                            "estimated_cost_usd": float(r[6]),
                            "average_latency_ms": float(r[7]),
                            "cache_hits": r[8],
                            "average_cache_age_seconds": float(r[9]) if r[9] is not None else None,
                            "max_reported_cache_ttl_seconds": r[10],
                            "cache_bypasses": r[11],
                        }
                        for r in rows
                    ]
                    return {
                        "tenant_id": tenant_id,
                        "since_hours": since_hours,
                        "groups": db_groups,
                        "estimated_cost_usd": sum(g["estimated_cost_usd"] for g in db_groups),
                        "actual_billed_cost_usd": None,
                        "calls": sum(g["calls"] for g in db_groups),
                        "tokens": sum(g["tokens"] for g in db_groups),
                    }
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in _in_memory_db.get("llm_usage", []):
        if row.get("tenant_id") != tenant_id:
            continue
        key = (row.get("provider"), row.get("model"), row.get("agent_name"), row.get("task_name"))
        group = groups.setdefault(
            key,
            {
                "provider": key[0],
                "model": key[1],
                "agent": key[2],
                "task": key[3],
                "calls": 0,
                "tokens": 0,
                "estimated_cost_usd": 0.0,
                "cache_hits": 0,
                "cache_bypasses": 0,
                "cache_ages": [],
            },
        )
        group["calls"] += 1
        group["tokens"] += int(row.get("total_tokens", 0))
        group["estimated_cost_usd"] += float(row.get("cost_estimate", 0))
        group["cache_hits"] += int(row.get("cache_status") == "prompt_prefix_hit")
        group["cache_bypasses"] += int(row.get("cache_status") == "bypass")
        if row.get("cache_age_seconds") is not None:
            group["cache_ages"].append(row["cache_age_seconds"])
    for group in groups.values():
        ages = group.pop("cache_ages")
        group["average_cache_age_seconds"] = sum(ages) / len(ages) if ages else None
    items = list(groups.values())
    return {
        "tenant_id": tenant_id,
        "since_hours": since_hours,
        "groups": items,
        "estimated_cost_usd": sum(g["estimated_cost_usd"] for g in items),
        "actual_billed_cost_usd": None,
        "calls": sum(g["calls"] for g in items),
        "tokens": sum(g["tokens"] for g in items),
    }


async def db_record_ai_generation(generation: dict[str, Any]) -> str:
    """Persist one AI generation execution with workflow and task attribution."""
    tenant_id = generation["tenant_id"]
    # Generation ledgers retain hashes and attribution, never raw prompts or model outputs.
    generation.pop("structured_output", None)
    generation_id = generation.get("generation_id") or f"gen_{uuid.uuid4().hex[:16]}"
    idempotency_key = generation["idempotency_key"]
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_generation_records (
                            generation_id, tenant_id, trip_id, correlation_id, attempt_id, event_id, user_id, agent_id, task_type, agent_name, task_name, provider, model, prompt_id, prompt_version, output_schema_version, validation_status, fallback_used, fallback_decisions, traceparent, status, input_hash, output_hash, prompt_tokens, completion_tokens, total_tokens, latency_ms, cost_estimate, error_code, idempotency_key, started_at, completed_at)
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()), %s::timestamptz)
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE SET
                            status = EXCLUDED.status,
                            output_hash = COALESCE(EXCLUDED.output_hash, ai_generation_records.output_hash),
                            prompt_tokens = EXCLUDED.prompt_tokens,
                            completion_tokens = EXCLUDED.completion_tokens,
                            total_tokens = EXCLUDED.total_tokens,
                            latency_ms = COALESCE(EXCLUDED.latency_ms, ai_generation_records.latency_ms),
                            cost_estimate = COALESCE(EXCLUDED.cost_estimate, ai_generation_records.cost_estimate),
                            completed_at = COALESCE(EXCLUDED.completed_at, ai_generation_records.completed_at)
                        RETURNING generation_id;""",
                        (
                            generation_id,
                            tenant_id,
                            generation.get("trip_id"),
                            generation["correlation_id"],
                            generation.get("attempt_id"),
                            generation.get("event_id"),
                            generation.get("user_id"),
                            generation.get("agent_id"),
                            generation.get("task_type"),
                            generation.get("agent_name", "unknown"),
                            generation.get("task_name", "unknown"),
                            generation.get("provider"),
                            generation.get("model"),
                            generation.get("prompt_id"),
                            generation.get("prompt_version"),
                            generation.get("output_schema_version"),
                            generation.get("validation_status"),
                            bool(generation.get("fallback_used", False)),
                            json.dumps(generation.get("fallback_decisions", [])),
                            generation.get("traceparent"),
                            generation.get("status", "COMPLETED"),
                            generation.get("input_hash"),
                            generation.get("output_hash"),
                            int(generation.get("prompt_tokens", 0)),
                            int(generation.get("completion_tokens", 0)),
                            int(generation.get("total_tokens", 0)),
                            generation.get("latency_ms"),
                            generation.get("cost_estimate"),
                            generation.get("error_code"),
                            idempotency_key,
                            generation.get("started_at"),
                            generation.get("completed_at"),
                        ),
                    )
                    row = await cur.fetchone()
                    return str(row[0])
    for existing in _in_memory_db["ai_generation_records"]:
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == idempotency_key
        ):
            existing.update({k: v for k, v in generation.items() if v is not None})
            return str(existing["generation_id"])
    generation["generation_id"] = generation_id
    _in_memory_db["ai_generation_records"].append(generation)
    return generation_id
