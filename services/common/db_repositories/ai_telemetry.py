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


async def db_record_ai_generation(generation: dict[str, Any]) -> str:
    """Persist one AI generation execution with workflow and task attribution."""
    tenant_id = generation["tenant_id"]
    generation_id = generation.get("generation_id") or f"gen_{uuid.uuid4().hex[:16]}"
    idempotency_key = generation["idempotency_key"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_generation_records (
                            generation_id, tenant_id, trip_id, correlation_id, attempt_id,
                            event_id, user_id, agent_id, task_type, agent_name, task_name, provider, model, prompt_id, prompt_version,
                            output_schema_version, validation_status, fallback_used, fallback_decisions, traceparent,
                            status, input_hash, output_hash, structured_output, prompt_tokens,
                            completion_tokens, total_tokens, latency_ms, cost_estimate,
                            error_code, idempotency_key, started_at, completed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                  %s::jsonb, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s,
                                  COALESCE(%s::timestamptz, NOW()), %s::timestamptz)
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE SET
                            status = EXCLUDED.status,
                            output_hash = COALESCE(EXCLUDED.output_hash, ai_generation_records.output_hash),
                            structured_output = COALESCE(EXCLUDED.structured_output, ai_generation_records.structured_output),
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
                            json.dumps(generation.get("structured_output"))
                            if generation.get("structured_output") is not None
                            else None,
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
