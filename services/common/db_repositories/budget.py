"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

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


_BUDGET_UPDATABLE_COLS = frozenset(
    {"category", "amount", "currency", "description", "date", "status"}
)

# _BUDGET_UPDATABLE_COLS = frozenset(
#     {
#         "category",
#         "allocated_amount",
#         "actual_amount",
#         "currency",
#         "notes",
#     }
# )


logger = logging.getLogger("travelbrain.db")


async def db_add_budget_entry(entry_dict: dict[str, Any]) -> str:
    entry_id = entry_dict.get("entry_id") or f"bud_{uuid.uuid4().hex[:12]}"
    trip_id = entry_dict["trip_id"]
    tenant_id = entry_dict.get("tenant_id", "default")
    category = entry_dict.get("category", "misc")
    allocated = entry_dict.get("allocated_amount", 0.0)
    actual = entry_dict.get("actual_amount", 0.0)
    currency = entry_dict.get("currency", "USD")
    notes = entry_dict.get("notes")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status FROM trips WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, tenant_id),
                    )
                    budget_parent = await cur.fetchone()
                    if not budget_parent:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    if budget_parent[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{budget_parent[1]}'"
                        )
                    await cur.execute(
                        "INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s);",
                        (
                            entry_id,
                            trip_id,
                            tenant_id,
                            category,
                            allocated,
                            actual,
                            currency,
                            notes,
                        ),
                    )
                    await cur.execute(
                        "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW(), updated_by = %s WHERE trip_id = %s AND tenant_id = %s;",
                        (entry_dict.get("user_id", "user"), trip_id, tenant_id),
                    )
                    await db_create_trip_version(
                        tenant_id,
                        trip_id,
                        entry_dict.get("user_id", "user"),
                        f"Added budget entry '{category}'",
                        conn=conn,
                    )
                return entry_id
    entry_dict["entry_id"] = entry_id
    _in_memory_db["budget_entries"].append(entry_dict)
    return entry_id


async def db_get_budget_entries(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at "
                        "FROM budget_entries WHERE trip_id = %s;",
                        (trip_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "entry_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "category": r[3],
                            "allocated_amount": float(r[4])
                            if r[4] is not None
                            else 0.0,
                            "actual_amount": float(r[5]) if r[5] is not None else 0.0,
                            "currency": r[6],
                            "notes": r[7],
                            "created_at": str(r[8]) if r[8] else None,
                            "updated_at": str(r[9]) if r[9] else None,
                        }
                        for r in rows
                    ]
    return [b for b in _in_memory_db["budget_entries"] if b.get("trip_id") == trip_id]


async def db_update_budget_entry(
    entry_id: str,
    updates: dict[str, Any] | None = None,
    tenant_id: str = "default",
    patch_dict: dict[str, Any] | None = None,
) -> bool:
    effective_updates = patch_dict if patch_dict is not None else (updates or {})
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id FROM budget_entries WHERE entry_id = %s AND tenant_id = %s FOR UPDATE;",
                        (entry_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    real_trip_id = row[0]
                    await cur.execute(
                        "SELECT trip_id, status FROM trips WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (real_trip_id, tenant_id),
                    )
                    budget_parent = await cur.fetchone()
                    if not budget_parent:
                        return False
                    if budget_parent[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{budget_parent[1]}'"
                        )
                    set_clauses: list[Any] = []
                    params: list[Any] = []
                    for k, v in effective_updates.items():
                        if k not in _BUDGET_UPDATABLE_COLS:
                            continue
                        col_ident = psycopg_sql.Identifier(k) if psycopg_sql else k
                        set_clauses.append(
                            psycopg_sql.SQL("{} = %s").format(col_ident)
                            if psycopg_sql
                            else f"{k} = %s"
                        )
                        params.append(v)
                    if not set_clauses:
                        return False
                    query: Any
                    if psycopg_sql:
                        set_clauses.append(psycopg_sql.SQL("updated_at = NOW()"))
                        query = psycopg_sql.SQL(
                            "UPDATE budget_entries SET {} WHERE entry_id = %s AND tenant_id = %s"
                        ).format(psycopg_sql.SQL(", ").join(set_clauses))
                    else:
                        set_clauses.append("updated_at = NOW()")
                        query = f"UPDATE budget_entries SET {', '.join(set_clauses)} WHERE entry_id = %s AND tenant_id = %s"
                    params.extend([entry_id, tenant_id])
                    await cur.execute(query, tuple(params))
                    if cur.rowcount:
                        await cur.execute(
                            "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW() WHERE trip_id = %s AND tenant_id = %s;",
                            (real_trip_id, tenant_id),
                        )
                        await db_create_trip_version(
                            tenant_id,
                            real_trip_id,
                            "user",
                            f"Updated budget entry '{entry_id}'",
                            conn=conn,
                        )
                        return True
                    return False
    for entry in _in_memory_db["budget_entries"]:
        if (
            entry.get("entry_id") == entry_id
            and entry.get("tenant_id", "default") == tenant_id
        ):
            entry.update(
                {
                    k: v
                    for k, v in effective_updates.items()
                    if k in _BUDGET_UPDATABLE_COLS
                }
            )
            entry["updated_at"] = datetime.now(UTC).isoformat()
            return True
    return False


async def db_delete_budget_entry(entry_id: str, tenant_id: str = "default") -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id FROM budget_entries WHERE entry_id = %s AND tenant_id = %s FOR UPDATE;",
                        (entry_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    real_trip_id = row[0]
                    await cur.execute(
                        "SELECT trip_id, status FROM trips WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (real_trip_id, tenant_id),
                    )
                    budget_parent = await cur.fetchone()
                    if not budget_parent:
                        return False
                    if budget_parent[1] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{budget_parent[1]}'"
                        )
                    await cur.execute(
                        "DELETE FROM budget_entries WHERE entry_id = %s AND tenant_id = %s;",
                        (entry_id, tenant_id),
                    )
                    if cur.rowcount:
                        await cur.execute(
                            "UPDATE trips SET lock_version = lock_version + 1, updated_at = NOW() WHERE trip_id = %s AND tenant_id = %s;",
                            (real_trip_id, tenant_id),
                        )
                        await db_create_trip_version(
                            tenant_id,
                            real_trip_id,
                            "user",
                            f"Deleted budget entry '{entry_id}'",
                            conn=conn,
                        )
                        return True
                    return False
    before = len(_in_memory_db["budget_entries"])
    _in_memory_db["budget_entries"] = [
        b
        for b in _in_memory_db["budget_entries"]
        if not (
            b.get("entry_id") == entry_id and b.get("tenant_id", "default") == tenant_id
        )
    ]
    return len(_in_memory_db["budget_entries"]) < before
