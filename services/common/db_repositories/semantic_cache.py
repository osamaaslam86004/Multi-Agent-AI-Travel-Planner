"""Database Repository for Tenant-Isolated Semantic Cache Persistence (Pillar 2 & RLS Parity)."""

import json
import logging
import math
import uuid
from typing import Any

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db.semantic_cache")


async def db_save_semantic_cache_entry(
    tenant_id: str,
    user_id: str,
    preference_hash: str,
    prompt_version_id: str,
    query_text: str,
    query_vector: list[float],
    payload_dict: dict[str, Any],
    min_expires_at_iso: str,
    cache_id: str | None = None,
) -> str:
    """Saves a vector semantic cache payload under strict PostgreSQL Row-Level Security."""
    if not tenant_id.strip() or not user_id.strip():
        raise ValueError("Tenant and user identifiers are required")
    if len(query_vector) != 1536 or any(not math.isfinite(value) for value in query_vector):
        raise ValueError("Semantic cache vectors must contain 1536 finite values")
    if not preference_hash.strip() or not prompt_version_id.strip():
        raise ValueError("Preference fingerprint and prompt version are required")
    if not query_text.strip():
        raise ValueError("Semantic cache query cannot be empty")
    vector_str = "[" + ",".join(str(v) for v in query_vector) + "]"
    cid = cache_id or f"cache_{uuid.uuid4().hex}"
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
                        (tenant_id, f"Tenant {tenant_id}"),
                    )
                    query = """
                        INSERT INTO tenant_iso_semantic_cache (
                            cache_id, tenant_id, user_id, preference_hash,
                            prompt_version_id, destination_geohash, query_text,
                            query_vector, response_json, min_expires_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s,
                            %s::vector, %s::jsonb, %s::timestamptz
                        )
                        ON CONFLICT (cache_id) DO UPDATE SET
                            tenant_id = EXCLUDED.tenant_id,
                            user_id = EXCLUDED.user_id,
                            preference_hash = EXCLUDED.preference_hash,
                            prompt_version_id = EXCLUDED.prompt_version_id,
                            destination_geohash = EXCLUDED.destination_geohash,
                            query_text = EXCLUDED.query_text,
                            query_vector = EXCLUDED.query_vector,
                            response_json = EXCLUDED.response_json,
                            min_expires_at = EXCLUDED.min_expires_at;
                    """
                    await cur.execute(
                        query,
                        (
                            cid,
                            tenant_id,
                            user_id,
                            preference_hash,
                            prompt_version_id,
                            "global",
                            query_text,
                            vector_str,
                            json.dumps(payload_dict),
                            min_expires_at_iso,
                        ),
                    )
                    return cid
    _in_memory_db.setdefault("tenant_iso_semantic_cache", []).append(
        {
            "cache_id": cid,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "preference_hash": preference_hash,
            "prompt_version_id": prompt_version_id,
            "query_text": query_text,
            "query_vector": list(query_vector),
            "response_json": dict(payload_dict),
            "min_expires_at": min_expires_at_iso,
        }
    )
    return cid


async def db_purge_semantic_cache_for_tenant(tenant_id: str) -> int:
    """Purges all tenant vector cache records under tenant RLS context."""
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM tenant_iso_semantic_cache WHERE tenant_id=%s", (tenant_id,)
                    )
                    return int(cur.rowcount or 0)
            return 0
    records = _in_memory_db.setdefault("tenant_iso_semantic_cache", [])
    retained = [item for item in records if item.get("tenant_id") != tenant_id]
    purged = len(records) - len(retained)
    _in_memory_db["tenant_iso_semantic_cache"] = retained
    return purged


async def db_record_semantic_cache_shadow_telemetry(record: dict[str, Any]) -> None:
    """Persist privacy-minimized semantic-cache shadow evaluation metrics."""
    import hashlib
    import hmac

    from services.core.config import get_settings

    tenant_id = str(record.get("tenant_id") or "").strip()
    user_id = str(record.get("user_id") or "").strip()
    cache_id = str(record.get("cache_id") or "").strip()
    if not tenant_id or not user_id or not cache_id:
        raise ValueError("Tenant, user, and cache identifiers are required for shadow telemetry")
    query_text = str(record.get("query_text") or "")
    fingerprint_key = get_settings().auth.jwt_secret_key.encode("utf-8")
    query_fingerprint = hmac.new(
        fingerprint_key, query_text.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    values = (
        cache_id,
        tenant_id,
        user_id,
        query_fingerprint,
        float(record.get("cosine_similarity_score", 0.0)),
        float(record.get("claim_parity_score", 0.0)),
        float(record.get("text_similarity_score", 0.0)),
        max(0.0, float(record.get("latency_saved_ms", 0.0))),
        max(0.0, float(record.get("token_cost_saved_usd", 0.0))),
        str(record.get("timestamp_iso") or ""),
        bool(record.get("pass_14day_benchmark", False)),
    )
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
                        (tenant_id, f"Tenant {tenant_id}"),
                    )
                    await cur.execute(
                        """INSERT INTO semantic_cache_shadow_telemetry (
                            cache_id, tenant_id, user_id, query_fingerprint,
                            cosine_similarity_score, claim_parity_score, text_similarity_score,
                            latency_saved_ms, token_cost_saved_usd, evaluated_at,
                            pass_14day_benchmark, adjudicated_correct,
                            unsupported_claim_delta_pct, p99_latency_ms, token_savings_pct
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::timestamptz,%s,%s,%s,%s,%s)""",
                        (
                            *values,
                            record.get("adjudicated_correct"),
                            record.get("unsupported_claim_delta_pct"),
                            record.get("p99_latency_ms"),
                            record.get("token_savings_pct"),
                        ),
                    )
                return
    from services.common.db_repositories.connections import _in_memory_db

    _in_memory_db.setdefault("semantic_cache_shadow_telemetry", []).append(
        {
            "cache_id": cache_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "query_fingerprint": query_fingerprint,
            "cosine_similarity_score": values[4],
            "claim_parity_score": values[5],
            "text_similarity_score": values[6],
            "latency_saved_ms": values[7],
            "token_cost_saved_usd": values[8],
            "timestamp_iso": values[9],
            "pass_14day_benchmark": values[10],
            "adjudicated_correct": record.get("adjudicated_correct"),
            "unsupported_claim_delta_pct": record.get("unsupported_claim_delta_pct"),
            "p99_latency_ms": record.get("p99_latency_ms"),
            "token_savings_pct": record.get("token_savings_pct"),
        }
    )
