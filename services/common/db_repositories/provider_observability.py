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


async def db_record_provider_provenance(prov_dict: dict[str, Any]) -> str:
    """Persist bounded, tenant-scoped provider provenance idempotently."""
    pid = prov_dict.get("provenance_id") or f"prov_{uuid.uuid4().hex[:12]}"
    trip_id = prov_dict["trip_id"]
    tenant_id = prov_dict.get("tenant_id", "default")
    idempotency_key = prov_dict.get("idempotency_key")
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO provider_provenance (
                            provenance_id, trip_id, tenant_id, provider_name, domain,
                            fetch_status, latency_ms, raw_payload_hash, fetched_at,
                            correlation_id, attempt_id, event_id, provider_id, expires_at,
                            source_url, freshness_seconds, metadata, idempotency_key
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                                  COALESCE(%s::timestamptz, NOW()), %s, %s, %s, %s,
                                  %s::timestamptz, %s, %s, %s::jsonb, %s)
                        ON CONFLICT (tenant_id, idempotency_key)
                        WHERE idempotency_key IS NOT NULL DO NOTHING;""",
                        (
                            pid,
                            trip_id,
                            tenant_id,
                            prov_dict.get("provider_name") or "unknown",
                            prov_dict.get("domain", "unknown"),
                            prov_dict.get("fetch_status", "unknown"),
                            prov_dict.get("latency_ms"),
                            prov_dict.get("raw_payload_hash"),
                            prov_dict.get("fetched_at"),
                            prov_dict.get("correlation_id"),
                            prov_dict.get("attempt_id"),
                            prov_dict.get("event_id"),
                            prov_dict.get("provider_id"),
                            prov_dict.get("expires_at"),
                            prov_dict.get("source_url"),
                            prov_dict.get("freshness_seconds"),
                            json.dumps(prov_dict.get("metadata") or {}),
                            idempotency_key,
                        ),
                    )
                return pid
    for existing in _in_memory_db["provider_provenance"]:
        if (
            idempotency_key
            and existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == idempotency_key
        ):
            return str(existing.get("provenance_id", pid))
    prov_dict["provenance_id"] = pid
    _in_memory_db["provider_provenance"].append(prov_dict)
    return pid


async def db_record_provider_usage(usage: dict[str, Any]) -> str:
    """Persist provider API usage with stable tenant-scoped idempotency."""
    tenant_id = usage["tenant_id"]
    usage_id = usage.get("usage_id") or f"pusg_{uuid.uuid4().hex[:14]}"
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO provider_usage (
                            usage_id, tenant_id, trip_id, correlation_id, attempt_id, event_id,
                            provider_id, provider_name, domain, operation, outcome, latency_ms,
                            retry_count, pricing_model, estimated_cost, actual_cost, currency,
                            quality_score, fetched_at, expires_at, idempotency_key
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                  %s, %s, %s, %s, %s::timestamptz, %s::timestamptz, %s)
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;""",
                        (
                            usage_id,
                            tenant_id,
                            usage.get("trip_id"),
                            usage.get("correlation_id"),
                            usage.get("attempt_id"),
                            usage.get("event_id"),
                            usage.get("provider_id") or "unknown",
                            usage.get("provider_name"),
                            usage.get("domain", "unknown"),
                            usage.get("operation", "search"),
                            usage.get("outcome", "unknown"),
                            usage.get("latency_ms"),
                            int(usage.get("retry_count", 0)),
                            usage.get("pricing_model", "unknown"),
                            usage.get("estimated_cost"),
                            usage.get("actual_cost"),
                            usage.get("currency"),
                            usage.get("quality_score"),
                            usage.get("fetched_at"),
                            usage.get("expires_at"),
                            usage["idempotency_key"],
                        ),
                    )
                    await cur.execute(
                        "SELECT usage_id FROM provider_usage WHERE tenant_id = %s AND idempotency_key = %s;",
                        (tenant_id, usage["idempotency_key"]),
                    )
                    row = await cur.fetchone()
                    return row[0] if row else usage_id
    for existing in _in_memory_db["provider_usage"]:
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == usage["idempotency_key"]
        ):
            return str(existing.get("usage_id", usage_id))
    usage["usage_id"] = usage_id
    _in_memory_db["provider_usage"].append(usage)
    return usage_id


async def db_record_provider_quality_observation(observation: dict[str, Any]) -> str:
    """Persist explainable provider quality components, not only an in-memory aggregate."""
    tenant_id = observation["tenant_id"]
    observation_id = observation.get("observation_id") or f"pq_{uuid.uuid4().hex[:14]}"
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO provider_quality_observations (
                            observation_id, tenant_id, trip_id, usage_id, provider_id, domain,
                            operation, total_score, component_scores, reason_codes, evidence_refs,
                            schema_version, observed_at, idempotency_key
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                                  %s::jsonb, %s, COALESCE(%s::timestamptz, NOW()), %s)
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;""",
                        (
                            observation_id,
                            tenant_id,
                            observation.get("trip_id"),
                            observation.get("usage_id"),
                            observation.get("provider_id") or "unknown",
                            observation.get("domain", "unknown"),
                            observation.get("operation", "search"),
                            float(observation["total_score"]),
                            json.dumps(observation.get("component_scores") or {}),
                            json.dumps(observation.get("reason_codes") or []),
                            json.dumps(observation.get("evidence_refs") or []),
                            observation.get("schema_version", "1.0"),
                            observation.get("observed_at"),
                            observation["idempotency_key"],
                        ),
                    )
                return observation_id
    for existing in _in_memory_db["provider_quality_observations"]:
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == observation["idempotency_key"]
        ):
            return str(existing.get("observation_id", observation_id))
    observation["observation_id"] = observation_id
    _in_memory_db["provider_quality_observations"].append(observation)
    return observation_id


async def db_list_trip_provenance(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT provenance_id, trip_id, tenant_id, provider_name, domain,
                                  fetch_status, latency_ms, raw_payload_hash, fetched_at,
                                  correlation_id, attempt_id, event_id, provider_id,
                                  expires_at, source_url, freshness_seconds, metadata,
                                  idempotency_key
                           FROM provider_provenance
                           WHERE trip_id = %s AND tenant_id = %s
                           ORDER BY fetched_at DESC;""",
                        (trip_id, tenant_id),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "provenance_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "provider_name": r[3],
                            "domain": r[4],
                            "fetch_status": r[5],
                            "latency_ms": r[6],
                            "raw_payload_hash": r[7],
                            "fetched_at": str(r[8]) if r[8] else None,
                            "correlation_id": r[9],
                            "attempt_id": r[10],
                            "event_id": r[11],
                            "provider_id": r[12],
                            "expires_at": str(r[13]) if r[13] else None,
                            "source_url": r[14],
                            "freshness_seconds": r[15],
                            "metadata": json.loads(r[16]) if isinstance(r[16], str) else r[16],
                            "idempotency_key": r[17],
                        }
                        for r in rows
                    ]
    return [
        p
        for p in _in_memory_db["provider_provenance"]
        if p.get("trip_id") == trip_id and p.get("tenant_id", "default") == tenant_id
    ]
