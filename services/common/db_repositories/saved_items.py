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


async def db_create_saved_item(item_dict: dict[str, Any]) -> str:
    saved_id = item_dict.get("saved_id") or f"saved_{uuid.uuid4().hex[:12]}"
    user_id = item_dict["user_id"]
    tenant_id = item_dict.get("tenant_id", "default")
    item_type = item_dict["item_type"]
    title = item_dict["title"]
    payload = json.dumps(item_dict["payload"])
    tags = json.dumps(item_dict.get("tags", []))
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO saved_items (saved_id, user_id, tenant_id, item_type, title, payload, tags) "
                        "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb);",
                        (saved_id, user_id, tenant_id, item_type, title, payload, tags),
                    )
                return saved_id
    item_dict["saved_id"] = saved_id
    _in_memory_db["saved_items"].append(item_dict)
    return saved_id


async def db_get_saved_items(
    user_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT saved_id, user_id, tenant_id, item_type, title, payload, tags, created_at "
                        "FROM saved_items WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "saved_id": r[0],
                            "user_id": r[1],
                            "tenant_id": r[2],
                            "item_type": r[3],
                            "title": r[4],
                            "payload": json.loads(r[5])
                            if isinstance(r[5], str)
                            else r[5],
                            "tags": json.loads(r[6]) if isinstance(r[6], str) else r[6],
                            "created_at": str(r[7]) if r[7] else None,
                        }
                        for r in rows
                    ]
    return [s for s in _in_memory_db["saved_items"] if s.get("user_id") == user_id]


async def db_delete_saved_item(
    saved_id: str, user_id: str, tenant_id: str = "default"
) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM saved_items WHERE saved_id = %s AND user_id = %s;",
                        (saved_id, user_id),
                    )
                    return bool(cur.rowcount > 0)
    before = len(_in_memory_db["saved_items"])
    _in_memory_db["saved_items"] = [
        s
        for s in _in_memory_db["saved_items"]
        if not (s.get("saved_id") == saved_id and s.get("user_id") == user_id)
    ]
    return len(_in_memory_db["saved_items"]) < before
