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


async def db_create_travel_document(doc_dict: dict[str, Any]) -> str:
    doc_id = doc_dict.get("doc_id") or f"doc_{uuid.uuid4().hex[:12]}"
    user_id = doc_dict["user_id"]
    trip_id = doc_dict.get("trip_id")
    tenant_id = doc_dict.get("tenant_id", "default")
    doc_type = doc_dict["doc_type"]
    title = doc_dict["title"]
    file_path = doc_dict.get("file_path")
    exp_date = doc_dict.get("expiration_date")
    metadata = json.dumps(doc_dict.get("metadata", {}))
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO travel_documents (doc_id, user_id, trip_id, tenant_id, doc_type, title, file_path, expiration_date, metadata) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                        (
                            doc_id,
                            user_id,
                            trip_id,
                            tenant_id,
                            doc_type,
                            title,
                            file_path,
                            exp_date,
                            metadata,
                        ),
                    )
                return doc_id
    doc_dict["doc_id"] = doc_id
    _in_memory_db["travel_documents"].append(doc_dict)
    return doc_id


async def db_create_notification(notif_dict: dict[str, Any]) -> str:
    nid = notif_dict.get("notification_id") or f"notif_{uuid.uuid4().hex[:12]}"
    user_id = notif_dict["user_id"]
    tenant_id = notif_dict.get("tenant_id", "default")
    ntype = notif_dict.get("type", "info")
    title = notif_dict["title"]
    body = notif_dict["body"]
    is_read = notif_dict.get("is_read", False)
    payload = json.dumps(notif_dict.get("payload", {}))
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO notifications (notification_id, user_id, tenant_id, type, title, body, is_read, payload) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                        (nid, user_id, tenant_id, ntype, title, body, is_read, payload),
                    )
                return nid
    notif_dict["notification_id"] = nid
    _in_memory_db["notifications"].append(notif_dict)
    return nid


async def db_create_user_feedback(fb_dict: dict[str, Any]) -> str:
    fid = fb_dict.get("feedback_id") or f"fb_{uuid.uuid4().hex[:12]}"
    user_id = fb_dict["user_id"]
    trip_id = fb_dict.get("trip_id")
    tenant_id = fb_dict.get("tenant_id", "default")
    rating = fb_dict["rating"]
    comments = fb_dict.get("comments")
    score = fb_dict.get("generation_quality_score")
    recommendation_id = fb_dict.get("recommendation_id")
    trip_version_id = fb_dict.get("trip_version_id")
    feedback_category = fb_dict.get("feedback_category")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_feedback (feedback_id, user_id, trip_id, tenant_id, rating, comments, generation_quality_score, recommendation_id, trip_version_id, feedback_category) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);",
                        (
                            fid,
                            user_id,
                            trip_id,
                            tenant_id,
                            rating,
                            comments,
                            score,
                            recommendation_id,
                            trip_version_id,
                            feedback_category,
                        ),
                    )
                return fid
    fb_dict["feedback_id"] = fid
    _in_memory_db["user_feedback"].append(fb_dict)
    return fid


async def db_list_travel_documents(
    user_id: str,
    trip_id: str | None = None,
    tenant_id: str = "default",
    replica: bool = True,
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    if trip_id:
                        await cur.execute(
                            "SELECT doc_id, user_id, trip_id, tenant_id, doc_type, title, file_path, expiration_date, metadata, created_at "
                            "FROM travel_documents WHERE user_id = %s AND trip_id = %s ORDER BY created_at DESC;",
                            (user_id, trip_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT doc_id, user_id, trip_id, tenant_id, doc_type, title, file_path, expiration_date, metadata, created_at "
                            "FROM travel_documents WHERE user_id = %s ORDER BY created_at DESC;",
                            (user_id,),
                        )
                    rows = await cur.fetchall()
                    return [
                        {
                            "doc_id": r[0],
                            "user_id": r[1],
                            "trip_id": r[2],
                            "tenant_id": r[3],
                            "doc_type": r[4],
                            "title": r[5],
                            "file_path": r[6],
                            "expiration_date": str(r[7]) if r[7] else None,
                            "metadata": json.loads(r[8]) if isinstance(r[8], str) else r[8],
                            "created_at": str(r[9]) if r[9] else None,
                        }
                        for r in rows
                    ]
    return [
        d
        for d in _in_memory_db["travel_documents"]
        if d.get("user_id") == user_id and (trip_id is None or d.get("trip_id") == trip_id)
    ]


async def db_delete_travel_document(doc_id: str, user_id: str, tenant_id: str = "default") -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM travel_documents WHERE doc_id = %s AND user_id = %s;",
                        (doc_id, user_id),
                    )
                    return bool(cur.rowcount > 0)
    before = len(_in_memory_db["travel_documents"])
    _in_memory_db["travel_documents"] = [
        d
        for d in _in_memory_db["travel_documents"]
        if not (d.get("doc_id") == doc_id and d.get("user_id") == user_id)
    ]
    return len(_in_memory_db["travel_documents"]) < before


async def db_list_user_notifications(
    user_id: str,
    unread_only: bool = False,
    tenant_id: str = "default",
    replica: bool = True,
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    if unread_only:
                        await cur.execute(
                            "SELECT notification_id, user_id, tenant_id, type, title, body, is_read, payload, created_at "
                            "FROM notifications WHERE user_id = %s AND is_read = FALSE ORDER BY created_at DESC;",
                            (user_id,),
                        )
                    else:
                        await cur.execute(
                            "SELECT notification_id, user_id, tenant_id, type, title, body, is_read, payload, created_at "
                            "FROM notifications WHERE user_id = %s ORDER BY created_at DESC;",
                            (user_id,),
                        )
                    rows = await cur.fetchall()
                    return [
                        {
                            "notification_id": r[0],
                            "user_id": r[1],
                            "tenant_id": r[2],
                            "type": r[3],
                            "title": r[4],
                            "body": r[5],
                            "is_read": r[6],
                            "payload": json.loads(r[7]) if isinstance(r[7], str) else r[7],
                            "created_at": str(r[8]) if r[8] else None,
                        }
                        for r in rows
                    ]
    return [
        n
        for n in _in_memory_db["notifications"]
        if n.get("user_id") == user_id and (not unread_only or not n.get("is_read", False))
    ]


async def db_mark_notification_read(
    notification_id: str, user_id: str, tenant_id: str = "default"
) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE notifications SET is_read = TRUE WHERE notification_id = %s AND user_id = %s;",
                        (notification_id, user_id),
                    )
                    return bool(cur.rowcount > 0)
    for n in _in_memory_db["notifications"]:
        if n.get("notification_id") == notification_id and n.get("user_id") == user_id:
            n["is_read"] = True
            return True
    return False


async def db_list_trip_feedback(
    trip_id: str | None = None, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    if trip_id:
                        await cur.execute(
                            "SELECT feedback_id, user_id, trip_id, tenant_id, rating, comments, generation_quality_score, created_at "
                            "FROM user_feedback WHERE trip_id = %s ORDER BY created_at DESC;",
                            (trip_id,),
                        )
                    else:
                        await cur.execute(
                            "SELECT feedback_id, user_id, trip_id, tenant_id, rating, comments, generation_quality_score, created_at "
                            "FROM user_feedback ORDER BY created_at DESC;"
                        )
                    rows = await cur.fetchall()
                    return [
                        {
                            "feedback_id": r[0],
                            "user_id": r[1],
                            "trip_id": r[2],
                            "tenant_id": r[3],
                            "rating": r[4],
                            "comments": r[5],
                            "generation_quality_score": r[6],
                            "created_at": str(r[7]) if r[7] else None,
                        }
                        for r in rows
                    ]
    return [
        f for f in _in_memory_db["user_feedback"] if trip_id is None or f.get("trip_id") == trip_id
    ]
