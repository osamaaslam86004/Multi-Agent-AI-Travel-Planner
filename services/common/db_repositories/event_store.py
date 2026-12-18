"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_admin_conn,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


async def record_trip_event(
    tenant_id: str,
    correlation_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> str:
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload) "
                        "VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            evt_id,
                            tenant_id,
                            correlation_id,
                            event_type,
                            json.dumps(payload),
                        ),
                    )
                return evt_id
    _in_memory_db["trip_events"].append(
        {
            "id": evt_id,
            "tenant_id": tenant_id,
            "correlation_id": correlation_id,
            "event_type": event_type,
            "payload": payload,
        }
    )
    return evt_id


async def db_purge_expired_trip_events(
    days: int = 90, dry_run: bool = False, batch_size: int = 1000
) -> int:
    """Purges transient audit trip_events records older than retention threshold across all tenants in bounded batches."""
    if days < 0 or batch_size < 1:
        raise ValueError(
            "Retention days must be non-negative and batch_size must be positive"
        )
    pool = await init_db_pool(service_name="trip_store")
    if pool is not None:
        if dry_run:
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT COUNT(*) FROM trip_events WHERE created_at < NOW() - (%s * INTERVAL '1 day');",
                            (days,),
                        )
                        row = await cur.fetchone()
                        return row[0] if row else 0
        total_deleted = 0
        while True:
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    break
                async with conn.cursor() as cur:
                    await cur.execute(
                        "WITH del AS ("
                        "  SELECT id FROM trip_events "
                        "  WHERE created_at < NOW() - (%s * INTERVAL '1 day') "
                        "  LIMIT %s"
                        ") DELETE FROM trip_events WHERE id IN (SELECT id FROM del);",
                        (days, batch_size),
                    )
                    deleted = cur.rowcount
                    total_deleted += deleted
                    if deleted < batch_size:
                        break
        return total_deleted
    cutoff = datetime.now(UTC) - timedelta(days=days)
    matched = [
        e
        for e in _in_memory_db["trip_events"]
        if (e.get("created_at") and str(e["created_at"]) < cutoff.isoformat())
    ]
    if not dry_run:
        _in_memory_db["trip_events"] = [
            e for e in _in_memory_db["trip_events"] if e not in matched
        ]
    return len(matched)
