"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from services.common.db_repositories._dispatch import db_create_trip_version
from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)
from services.shared.exceptions import TripStateConflictError

try:
    import psycopg
    from psycopg import sql as psycopg_sql

    # import psycopg_pool
    from psycopg_pool import AsyncConnectionPool
    from psycopg_pool.errors import PoolTimeout

    _PSYCOPG_ERRORS: tuple[type[BaseException], ...] = (psycopg.Error, PoolTimeout)
except ImportError:
    psycopg = None  # type: ignore[assignment, no-redef]
    psycopg_sql = None  # type: ignore[assignment, no-redef]
    psycopg_pool = None  # type: ignore[assignment, no-redef]
    AsyncConnectionPool = None  # type: ignore[assignment, misc, no-redef]
    PoolTimeout = Exception  # type: ignore[assignment, misc, no-redef]
    _PSYCOPG_ERRORS = ()

logger = logging.getLogger("travelbrain.db")

_ITINERARY_UPDATABLE_COLS = frozenset(
    {
        "title",
        "description",
        "category",
        "start_time",
        "end_time",
        "location_name",
        "latitude",
        "longitude",
        "estimated_cost",
        "currency",
        "booking_reference",
        "metadata",
    }
)


async def db_create_itinerary_item(item_dict: dict[str, Any]) -> str:
    item_id = item_dict.get("item_id") or f"item_{uuid.uuid4().hex[:12]}"
    trip_id = item_dict["trip_id"]
    tenant_id = item_dict.get("tenant_id", "default")
    day_number = item_dict["day_number"]
    sort_order = item_dict.get("sort_order") or 0
    title = item_dict["title"]
    description = item_dict.get("description")
    category = item_dict.get("category", "activity")
    start_time = item_dict.get("start_time")
    end_time = item_dict.get("end_time")
    location_name = item_dict.get("location_name")
    latitude = item_dict.get("latitude")
    longitude = item_dict.get("longitude")
    estimated_cost = item_dict.get("estimated_cost", 0.0)
    currency = item_dict.get("currency", "USD")
    booking_ref = item_dict.get("booking_reference")
    user_id = item_dict.get("user_id", "unknown")
    meta = item_dict.get("metadata") or {}
    expected_lock_version = item_dict.get("expected_lock_version")
    if expected_lock_version is None:
        raise ValueError(
            "expected_lock_version is required for itinerary item creation"
        )
    if "edit" not in meta:
        meta["edit"] = {
            "is_user_edited": True,
            "edited_by": user_id,
            "edited_at": datetime.now(UTC).isoformat(),
            "edit_source": "create",
            "locked_from_regeneration": True,
        }
    metadata = json.dumps(meta)
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    if t_row[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{t_row[1]}'"
                        )
                    if int(t_row[2]) != int(expected_lock_version):
                        raise TripStateConflictError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {t_row[2]}"
                        )
                    real_trip_id = t_row[0]
                    await cur.execute(
                        "SELECT COUNT(*) FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                        (real_trip_id, tenant_id, day_number),
                    )
                    day_count = int((await cur.fetchone())[0])
                    if sort_order <= 0:
                        sort_order = day_count + 1
                    if sort_order > day_count + 1:
                        raise ValueError(
                            "sort_order cannot exceed the day's item count plus one"
                        )
                    await cur.execute(
                        "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                        (real_trip_id, tenant_id, day_number),
                    )
                    await cur.execute(
                        "INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, "
                        "category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata) "
                        "VALUES (%s, %s, %s, %s, -1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                        (
                            item_id,
                            real_trip_id,
                            tenant_id,
                            day_number,
                            title,
                            description,
                            category,
                            start_time,
                            end_time,
                            location_name,
                            latitude,
                            longitude,
                            estimated_cost,
                            currency,
                            booking_ref,
                            metadata,
                        ),
                    )
                    await cur.execute(
                        """
                        WITH desired AS (
                            SELECT item_id,
                                CASE WHEN item_id = %s THEN %s
                                     ELSE (sort_order - 1000000) + CASE WHEN (sort_order - 1000000) >= %s THEN 1 ELSE 0 END
                                END AS desired_order
                            FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s
                        ), ranked AS (
                            SELECT item_id, ROW_NUMBER() OVER (ORDER BY desired_order, item_id) AS new_sort FROM desired
                        )
                        UPDATE itinerary_items i SET sort_order = ranked.new_sort, updated_at = NOW()
                        FROM ranked WHERE i.item_id = ranked.item_id;
                        """,
                        (
                            item_id,
                            sort_order,
                            sort_order,
                            real_trip_id,
                            tenant_id,
                            day_number,
                        ),
                    )
                    await cur.execute(
                        "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s;",
                        (user_id, real_trip_id, tenant_id),
                    )
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"Added itinerary item '{title}'",
                        conn=conn,
                    )
                return item_id
    item_dict["item_id"] = item_id
    item_dict["sort_order"] = sort_order if sort_order > 0 else 1
    _in_memory_db["itinerary_items"].append(item_dict)
    return item_id


async def db_get_itinerary_items(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT item_id, trip_id, tenant_id, day_number, sort_order, title, description, category, "
                        "start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at "
                        "FROM itinerary_items WHERE trip_id = %s ORDER BY day_number ASC, sort_order ASC;",
                        (trip_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "item_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "day_number": r[3],
                            "sort_order": r[4],
                            "title": r[5],
                            "description": r[6],
                            "category": r[7],
                            "start_time": str(r[8]) if r[8] else None,
                            "end_time": str(r[9]) if r[9] else None,
                            "location_name": r[10],
                            "latitude": r[11],
                            "longitude": r[12],
                            "estimated_cost": float(r[13])
                            if r[13] is not None
                            else 0.0,
                            "currency": r[14],
                            "booking_reference": r[15],
                            "metadata": json.loads(r[16])
                            if isinstance(r[16], str)
                            else r[16],
                            "created_at": str(r[17]) if r[17] else None,
                            "updated_at": str(r[18]) if r[18] else None,
                        }
                        for r in rows
                    ]
    return [i for i in _in_memory_db["itinerary_items"] if i.get("trip_id") == trip_id]


async def db_update_itinerary_item(
    item_id: str,
    tenant_id: str,
    trip_id: str,
    updates: dict[str, Any] | None = None,
    user_id: str | None = None,
    patch_dict: dict[str, Any] | None = None,
    expected_lock_version: int | None = None,
) -> bool:
    effective_updates = patch_dict if patch_dict is not None else (updates or {})
    if expected_lock_version is None:
        raise ValueError("expected_lock_version is required for itinerary item updates")
    if {"day_number", "sort_order"}.intersection(effective_updates):
        raise ValueError(
            "Use the dedicated move/reorder operations to change day_number or sort_order"
        )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    parent = await cur.fetchone()
                    if not parent:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    if parent[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{parent[1]}'"
                        )
                    if int(parent[2]) != int(expected_lock_version):
                        raise TripStateConflictError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {parent[2]}"
                        )
                    expected_trip_id = parent[0]
                    await cur.execute(
                        "SELECT trip_id, day_number FROM itinerary_items WHERE item_id = %s AND tenant_id = %s AND trip_id = %s FOR UPDATE;",
                        (item_id, tenant_id, expected_trip_id),
                    )
                    item_row = await cur.fetchone()
                    if not item_row:
                        return False
                    real_trip_id = item_row[0]
                    set_clauses: list[Any] = []
                    params = []
                    for k, v in effective_updates.items():
                        if k not in _ITINERARY_UPDATABLE_COLS:
                            continue
                        col_ident = psycopg_sql.Identifier(k) if psycopg_sql else k
                        if k == "metadata":
                            set_clauses.append(
                                psycopg_sql.SQL("{} = %s::jsonb").format(col_ident)
                                if psycopg_sql
                                else f"{k} = %s::jsonb"
                            )
                            params.append(json.dumps(v))
                        else:
                            set_clauses.append(
                                psycopg_sql.SQL("{} = %s").format(col_ident)
                                if psycopg_sql
                                else f"{k} = %s"
                            )
                            params.append(v)
                    # Merge user edit metadata provenance
                    edit_metadata = {
                        "is_user_edited": True,
                        "edited_by": user_id or "unknown",
                        "edited_at": datetime.now(UTC).isoformat(),
                        "edit_source": "update",
                        "locked_from_regeneration": True,
                    }
                    if psycopg_sql:
                        set_clauses.append(
                            psycopg_sql.SQL(
                                "metadata = jsonb_set(COALESCE(metadata, '{}'::jsonb), '{edit}', %s::jsonb)"
                            )
                        )
                    else:
                        set_clauses.append(
                            "metadata = jsonb_set(COALESCE(metadata, '{}'::jsonb), '{edit}', %s::jsonb)"
                        )
                    params.append(json.dumps(edit_metadata))
                    query: Any
                    if psycopg_sql:
                        set_clauses.append(psycopg_sql.SQL("updated_at = NOW()"))
                        query = psycopg_sql.SQL(
                            "UPDATE itinerary_items SET {} WHERE item_id = %s AND tenant_id = %s;"
                        ).format(psycopg_sql.SQL(", ").join(set_clauses))
                    else:
                        set_clauses.append("updated_at = NOW()")
                        query = f"UPDATE itinerary_items SET {', '.join(set_clauses)} WHERE item_id = %s AND tenant_id = %s;"
                    params.extend([item_id, tenant_id])
                    await cur.execute(query, tuple(params))
                    updated = cur.rowcount > 0
                    if updated:
                        await cur.execute(
                            "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;",
                            (user_id or "user", real_trip_id, tenant_id),
                        )
                        await db_create_trip_version(
                            tenant_id,
                            real_trip_id,
                            user_id or "user",
                            f"Updated itinerary item '{item_id}'",
                            conn=conn,
                        )
                    return updated
    for item in _in_memory_db["itinerary_items"]:
        if item.get("item_id") == item_id:
            item.update(
                {
                    k: v
                    for k, v in effective_updates.items()
                    if k in _ITINERARY_UPDATABLE_COLS
                }
            )
            item["updated_at"] = datetime.now(UTC).isoformat()
            return True
    return False


async def db_delete_itinerary_item(
    item_id: str,
    tenant_id: str,
    trip_id: str,
    user_id: str | None = None,
    expected_lock_version: int | None = None,
) -> bool:
    if expected_lock_version is None:
        raise ValueError(
            "expected_lock_version is required for itinerary item deletion"
        )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if trip_id:
                        await cur.execute(
                            "SELECT trip_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                            (trip_id, trip_id, tenant_id),
                        )
                        parent = await cur.fetchone()
                        if not parent:
                            raise KeyError(f"Trip '{trip_id}' not found")
                        if parent[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                            raise TripStateConflictError(
                                f"Trip cannot be edited while in state '{parent[1]}'"
                            )
                        if int(parent[2]) != int(expected_lock_version):
                            raise TripStateConflictError(
                                f"Lock version conflict: expected {expected_lock_version}, current is {parent[2]}"
                            )
                        expected_trip_id = parent[0]
                    else:
                        expected_trip_id = None
                    if expected_trip_id is not None:
                        await cur.execute(
                            "SELECT trip_id, day_number FROM itinerary_items WHERE item_id = %s AND tenant_id = %s AND trip_id = %s FOR UPDATE;",
                            (item_id, tenant_id, expected_trip_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT trip_id, day_number FROM itinerary_items WHERE item_id = %s AND tenant_id = %s FOR UPDATE;",
                            (item_id, tenant_id),
                        )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    real_trip_id, day_num = row[0], row[1]
                    await cur.execute(
                        "DELETE FROM itinerary_items WHERE item_id = %s AND tenant_id = %s;",
                        (item_id, tenant_id),
                    )
                    deleted = cur.rowcount > 0
                    if deleted:
                        # Move existing values out of the target range before assigning 1..N.
                        await cur.execute(
                            "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                            (real_trip_id, tenant_id, day_num),
                        )
                        await cur.execute(
                            """
                            WITH reordered AS (
                                SELECT item_id, ROW_NUMBER() OVER (ORDER BY sort_order, created_at, item_id) AS new_sort
                                FROM itinerary_items
                                WHERE trip_id = %s AND tenant_id = %s AND day_number = %s
                            )
                            UPDATE itinerary_items i
                            SET sort_order = r.new_sort, updated_at = NOW()
                            FROM reordered r
                            WHERE i.item_id = r.item_id;
                            """,
                            (real_trip_id, tenant_id, day_num),
                        )
                        await cur.execute(
                            "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;",
                            (user_id or "user", real_trip_id, tenant_id),
                        )
                        await db_create_trip_version(
                            tenant_id,
                            real_trip_id,
                            user_id or "user",
                            f"Deleted itinerary item '{item_id}'",
                            conn=conn,
                        )
                    return deleted
    before = len(_in_memory_db["itinerary_items"])
    _in_memory_db["itinerary_items"] = [
        i for i in _in_memory_db["itinerary_items"] if i.get("item_id") != item_id
    ]
    return len(_in_memory_db["itinerary_items"]) < before


async def db_reorder_itinerary_items(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    day_number: int,
    ordered_item_ids: list[str],
    expected_lock_version: int | None = None,
) -> list[dict[str, Any]]:
    """
    Reorders items in a day using trip row lock and continuous sort order (Gap C).
    """
    if expected_lock_version is None:
        raise ValueError("expected_lock_version is required for itinerary reorder")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id = t_row[0]
                    if t_row[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{t_row[1]}'"
                        )
                    if int(t_row[2]) != int(expected_lock_version):
                        raise TripStateConflictError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {t_row[2]}"
                        )
                    if len(ordered_item_ids) != len(set(ordered_item_ids)):
                        raise ValueError("ordered_item_ids must not contain duplicates")
                    await cur.execute(
                        "SELECT item_id FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s FOR UPDATE;",
                        (real_trip_id, tenant_id, day_number),
                    )
                    existing_ids = {r[0] for r in await cur.fetchall()}
                    if set(ordered_item_ids) != existing_ids:
                        raise ValueError(
                            "Reorder must include every item in the requested day exactly once"
                        )
                    await cur.execute(
                        "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                        (real_trip_id, tenant_id, day_number),
                    )
                    for idx, item_id in enumerate(ordered_item_ids, start=1):
                        await cur.execute(
                            """
                            UPDATE itinerary_items
                            SET sort_order = %s,
                                updated_at = NOW(),
                                metadata = jsonb_set(
                                    COALESCE(metadata, '{}'::jsonb),
                                    '{edit}',
                                    COALESCE(metadata->'edit', '{}'::jsonb) || jsonb_build_object(
                                        'is_user_edited', true,
                                        'edited_by', %s,
                                        'edited_at', NOW(),
                                        'edit_source', 'reorder',
                                        'locked_from_regeneration', true
                                    )
                                )
                            WHERE item_id = %s AND trip_id = %s AND tenant_id = %s AND day_number = %s;
                            """,
                            (
                                idx,
                                user_id,
                                item_id,
                                real_trip_id,
                                tenant_id,
                                day_number,
                            ),
                        )
                    await cur.execute(
                        "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;",
                        (user_id, real_trip_id, tenant_id),
                    )
                    await cur.execute(
                        "SELECT item_id, day_number, sort_order, title, category, metadata FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s ORDER BY sort_order;",
                        (real_trip_id, tenant_id, day_number),
                    )
                    updated = [
                        {
                            "item_id": r[0],
                            "day_number": r[1],
                            "sort_order": r[2],
                            "title": r[3],
                            "category": r[4],
                            "metadata": r[5],
                        }
                        for r in await cur.fetchall()
                    ]
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"Reordered day {day_number} items",
                        conn=conn,
                    )
                    return updated
    return []


async def db_move_itinerary_item(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    item_id: str,
    target_day_number: int,
    target_sort_order: int | None = None,
    expected_lock_version: int | None = None,
) -> dict[str, Any]:
    """Move an item with parent-row serialization and collision-free contiguous rebalancing."""
    if target_day_number < 1 or (
        target_sort_order is not None and target_sort_order < 1
    ):
        raise ValueError("day_number and sort_order must be positive integers")
    if expected_lock_version is None:
        raise ValueError("expected_lock_version is required for itinerary item moves")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    parent = await cur.fetchone()
                    if not parent:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, trip_status, current_lock_version = parent
                    if trip_status in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{trip_status}'"
                        )
                    if int(current_lock_version) != int(expected_lock_version):
                        raise TripStateConflictError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {current_lock_version}"
                        )
                    await cur.execute(
                        "SELECT day_number, sort_order FROM itinerary_items WHERE item_id = %s AND tenant_id = %s AND trip_id = %s FOR UPDATE;",
                        (item_id, tenant_id, real_trip_id),
                    )
                    item_row = await cur.fetchone()
                    if not item_row:
                        raise KeyError(
                            f"Item '{item_id}' not found on trip '{trip_id}'"
                        )
                    old_day_number, old_sort_order = int(item_row[0]), int(item_row[1])
                    same_day = old_day_number == target_day_number
                    await cur.execute(
                        "SELECT COUNT(*), COALESCE(MAX(sort_order), 0) FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s AND item_id <> %s;",
                        (real_trip_id, tenant_id, target_day_number, item_id),
                    )
                    target_count, _target_max = await cur.fetchone()
                    if target_sort_order is None:
                        target_sort_order = int(target_count) + 1
                    if target_sort_order > int(target_count) + 1:
                        raise ValueError(
                            "target_sort_order cannot exceed the destination day's item count plus one"
                        )
                    await cur.execute(
                        """
                        UPDATE itinerary_items
                        SET day_number = %s,
                            sort_order = -1,
                            updated_at = NOW(),
                            metadata = jsonb_set(
                                COALESCE(metadata, '{}'::jsonb),
                                '{edit}',
                                COALESCE(metadata->'edit', '{}'::jsonb) || jsonb_build_object(
                                    'is_user_edited', true,
                                    'edited_by', %s,
                                    'edited_at', NOW(),
                                    'edit_source', 'move',
                                    'locked_from_regeneration', true
                                )
                            )
                        WHERE item_id = %s AND trip_id = %s AND tenant_id = %s;
                        """,
                        (target_day_number, user_id, item_id, real_trip_id, tenant_id),
                    )
                    # Offset all other destination keys so assigning 1..N cannot collide
                    # with an immediate unique (trip_id, day_number, sort_order) index.
                    await cur.execute(
                        "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s AND item_id <> %s;",
                        (real_trip_id, tenant_id, target_day_number, item_id),
                    )
                    await cur.execute(
                        """
                        WITH desired AS (
                            SELECT item_id,
                                CASE
                                    WHEN item_id = %s THEN %s
                                    ELSE
                                        (sort_order - 1000000)
                                        - CASE WHEN %s AND (sort_order - 1000000) > %s THEN 1 ELSE 0 END
                                        + CASE WHEN (
                                            (sort_order - 1000000)
                                            - CASE WHEN %s AND (sort_order - 1000000) > %s THEN 1 ELSE 0 END
                                          ) >= %s THEN 1 ELSE 0 END
                                END AS desired_order
                            FROM itinerary_items
                            WHERE trip_id = %s AND tenant_id = %s AND day_number = %s
                        ), ranked AS (
                            SELECT item_id, ROW_NUMBER() OVER (ORDER BY desired_order, item_id) AS new_sort
                            FROM desired
                        )
                        UPDATE itinerary_items i
                        SET sort_order = ranked.new_sort, updated_at = NOW()
                        FROM ranked WHERE i.item_id = ranked.item_id;
                        """,
                        (
                            item_id,
                            target_sort_order,
                            same_day,
                            old_sort_order,
                            same_day,
                            old_sort_order,
                            target_sort_order,
                            real_trip_id,
                            tenant_id,
                            target_day_number,
                        ),
                    )
                    if not same_day:
                        await cur.execute(
                            "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                            (real_trip_id, tenant_id, old_day_number),
                        )
                        await cur.execute(
                            """
                            WITH ranked AS (
                                SELECT item_id, ROW_NUMBER() OVER (ORDER BY sort_order, created_at, item_id) AS new_sort
                                FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s
                            )
                            UPDATE itinerary_items i SET sort_order = ranked.new_sort, updated_at = NOW()
                            FROM ranked WHERE i.item_id = ranked.item_id;
                            """,
                            (real_trip_id, tenant_id, old_day_number),
                        )
                    await cur.execute(
                        "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;",
                        (user_id, real_trip_id, tenant_id),
                    )
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"Moved item {item_id} to day {target_day_number}",
                        conn=conn,
                    )
                    await cur.execute(
                        "SELECT item_id, day_number, sort_order, title, category, metadata FROM itinerary_items WHERE item_id = %s AND trip_id = %s AND tenant_id = %s;",
                        (item_id, real_trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    return {
                        "item_id": row[0],
                        "day_number": row[1],
                        "sort_order": row[2],
                        "title": row[3],
                        "category": row[4],
                        "metadata": row[5],
                    }
    raise KeyError(f"Trip '{trip_id}' not found")
