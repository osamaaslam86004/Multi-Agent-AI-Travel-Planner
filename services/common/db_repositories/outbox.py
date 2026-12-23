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


async def write_outbox(
    tenant_id: str,
    correlation_id: str,
    stream_name: str,
    event_type: str,
    payload: dict[str, Any],
) -> str:
    """Persist an outbox event only; durable trips are created by lifecycle APIs, never lazily here."""
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("write_outbox requires a non-empty tenant_id")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb) RETURNING id;",
                        (
                            tenant_id,
                            correlation_id,
                            stream_name,
                            event_type,
                            json.dumps(payload),
                        ),
                    )
                    row = await cur.fetchone()
                    return str(row[0])
    memory_outbox_id = f"outbox:{uuid.uuid4().hex}"
    _in_memory_db["outbox"].append(
        {
            "id": memory_outbox_id,
            "tenant_id": tenant_id,
            "correlation_id": correlation_id,
            "stream_name": stream_name,
            "event_type": event_type,
            "payload": payload,
            "processed": False,
        }
    )
    return memory_outbox_id


async def relay_outbox(event_bus: Any) -> int:
    relayed_count = 0
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, tenant_id, correlation_id, stream_name, event_type, payload "
                        "FROM outbox WHERE processed = FALSE ORDER BY created_at ASC LIMIT 50 FOR UPDATE SKIP LOCKED;"
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        outbox_id, _tenant_id, cid, stream, event_type, payload = row
                        if isinstance(payload, str):
                            payload = json.loads(payload)
                        from services.common.schemas import CloudEvent

                        if isinstance(payload, dict) and all(
                            key in payload
                            for key in ("specversion", "id", "source", "type", "data")
                        ):
                            ce = CloudEvent[Any](**payload)
                            if not ce.subject:
                                ce.subject = cid
                        else:
                            traceparent = (
                                payload.pop("_traceparent", None)
                                if isinstance(payload, dict)
                                else None
                            )
                            ce = CloudEvent[Any](
                                id=f"outbox:{outbox_id}",
                                source="/services/outbox-relay",
                                type=event_type,
                                subject=cid,
                                traceparent=traceparent,
                                data=payload,
                            )
                        await event_bus.publish(stream, ce)
                        await cur.execute(
                            "UPDATE outbox SET processed = TRUE, processed_at = NOW() WHERE id = %s;",
                            (outbox_id,),
                        )
                        relayed_count += 1
                return relayed_count
    for item in _in_memory_db["outbox"]:
        if not item["processed"]:
            from services.common.schemas import CloudEvent

            payload = item["payload"]
            if isinstance(payload, dict) and all(
                key in payload for key in ("specversion", "id", "source", "type", "data")
            ):
                ce = CloudEvent[Any](**payload)
            else:
                traceparent = (
                    payload.pop("_traceparent", None) if isinstance(payload, dict) else None
                )
                stable_id = (
                    item.get("id")
                    or f"outbox:{item['tenant_id']}:{item['correlation_id']}:{item['event_type']}"
                )
                ce = CloudEvent[Any](
                    id=stable_id,
                    source="/services/outbox-relay",
                    type=item["event_type"],
                    subject=item["correlation_id"],
                    traceparent=traceparent,
                    data=payload,
                )
            await event_bus.publish(item["stream_name"], ce)
            item["processed"] = True
            relayed_count += 1
    return relayed_count


async def db_purge_expired_outbox(
    days: int = 7, dry_run: bool = False, batch_size: int = 1000
) -> int:
    """Purges processed outbox records older than retention threshold across all tenants in bounded batches."""
    if days < 0 or batch_size < 1:
        raise ValueError("Retention days must be non-negative and batch_size must be positive")
    pool = await init_db_pool(service_name="trip_store")
    if pool is not None:
        if dry_run:
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT COUNT(*) FROM outbox WHERE processed = TRUE AND processed_at < NOW() - (%s * INTERVAL '1 day');",
                            (days,),
                        )
                        row = await cur.fetchone()
                        return row[0] if row else 0
        total_deleted = 0
        while True:
            async with get_admin_conn(statement_timeout_ms=60000) as conn:
                if not conn:
                    break
                async with conn.cursor() as cur:
                    await cur.execute(
                        "WITH del AS ("
                        "  SELECT id FROM outbox "
                        "  WHERE processed = TRUE AND processed_at < NOW() - (%s * INTERVAL '1 day') "
                        "  LIMIT %s"
                        ") DELETE FROM outbox WHERE id IN (SELECT id FROM del);",
                        (days, batch_size),
                    )
                    deleted = cur.rowcount
                    total_deleted += deleted
                    if deleted < batch_size:
                        break
        return total_deleted
    cutoff = datetime.now(UTC) - timedelta(days=days)
    matched = [
        o
        for o in _in_memory_db["outbox"]
        if (
            o.get("processed")
            and o.get("processed_at")
            and str(o["processed_at"]) < cutoff.isoformat()
        )
    ]
    if not dry_run:
        _in_memory_db["outbox"] = [o for o in _in_memory_db["outbox"] if o not in matched]
    return len(matched)
