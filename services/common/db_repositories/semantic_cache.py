"""Database Repository for Tenant-Isolated Semantic Cache Persistence (Pillar 2 & RLS Parity)."""

import json
import logging
import math
import uuid
from typing import Any

from services.common.db_repositories.connections import get_tenant_conn, init_db_pool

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
    return 0
