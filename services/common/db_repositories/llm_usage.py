"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import logging
import uuid

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


def calculate_cost(
    provider_name: str, model_name: str, prompt_tokens: int, completion_tokens: int
) -> float:
    p_lower = provider_name.lower()
    if "groq" in p_lower:
        return (prompt_tokens * 0.59 / 1_000_000.0) + (completion_tokens * 0.79 / 1_000_000.0)
    elif "gemini" in p_lower:
        return (prompt_tokens * 0.15 / 1_000_000.0) + (completion_tokens * 0.60 / 1_000_000.0)
    return 0.0


async def record_llm_usage(
    tenant_id: str,
    user_id: str,
    correlation_id: str,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    latency_ms: float,
    cost_estimate: float | None = None,
    *,
    trip_id: str | None = None,
    attempt_id: str | None = None,
    generation_id: str | None = None,
    event_id: str | None = None,
    agent_name: str | None = None,
    task_name: str | None = None,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    cache_status: str | None = None,
    cache_hit_tokens: int = 0,
    cache_ttl_seconds: int | None = None,
    cache_age_seconds: int | None = None,
    cache_scope: str | None = None,
    idempotency_key: str | None = None,
) -> str:
    usage_id = f"usg_{uuid.uuid4().hex[:12]}"
    idempotency_key = (
        idempotency_key or f"{correlation_id}:{agent_name or 'llm'}:{task_name or model}"
    )
    cost = (
        cost_estimate
        if cost_estimate is not None
        else calculate_cost(provider, model, prompt_tokens, completion_tokens)
    )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO llm_usage (id, tenant_id, user_id, correlation_id, provider, model, prompt_tokens, completion_tokens, total_tokens, latency_ms, cost_estimate, trip_id, attempt_id, generation_id, event_id, agent_name, task_name, prompt_id, prompt_version, cache_status, cache_hit_tokens, cache_ttl_seconds, cache_age_seconds, cache_scope, prompt_model_version, idempotency_key) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING;",
                        (
                            usage_id,
                            tenant_id,
                            user_id,
                            correlation_id,
                            provider,
                            model,
                            prompt_tokens,
                            completion_tokens,
                            total_tokens,
                            latency_ms,
                            cost,
                            trip_id,
                            attempt_id,
                            generation_id,
                            event_id,
                            agent_name,
                            task_name,
                            prompt_id,
                            prompt_version,
                            cache_status,
                            cache_hit_tokens,
                            cache_ttl_seconds,
                            cache_age_seconds,
                            cache_scope,
                            model,
                            idempotency_key,
                        ),
                    )
                return usage_id
    for existing_usage in _in_memory_db["llm_usage"]:
        if (
            existing_usage.get("tenant_id") == tenant_id
            and existing_usage.get("idempotency_key") == idempotency_key
        ):
            return str(existing_usage["id"])
    _in_memory_db["llm_usage"].append(
        {
            "id": usage_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "correlation_id": correlation_id,
            "provider": provider,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "latency_ms": latency_ms,
            "cost_estimate": cost,
            "trip_id": trip_id,
            "attempt_id": attempt_id,
            "generation_id": generation_id,
            "event_id": event_id,
            "agent_name": agent_name,
            "task_name": task_name,
            "prompt_id": prompt_id,
            "cache_status": cache_status,
            "cache_hit_tokens": cache_hit_tokens,
            "cache_ttl_seconds": cache_ttl_seconds,
            "cache_age_seconds": cache_age_seconds,
            "cache_scope": cache_scope,
            "prompt_version": prompt_version,
            "idempotency_key": idempotency_key,
        }
    )
    return usage_id
