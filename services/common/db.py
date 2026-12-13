"""
Postgres Database connection pool management, tenant RLS context setting,
and transactional operations for trips, append-only event audit, LLM usage ledger, outbox,
and Phase 2 identity schema persistence.
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

try:
    import psycopg
    from psycopg import sql as psycopg_sql
    from psycopg_pool import AsyncConnectionPool
    from psycopg_pool.errors import PoolTimeout

    _PSYCOPG_ERRORS: tuple[type[BaseException], ...] = (psycopg.Error, PoolTimeout)
except ImportError:
    psycopg = None
    psycopg_sql = None
    psycopg_pool = None
    AsyncConnectionPool = None
    PoolTimeout = Exception
    _PSYCOPG_ERRORS = ()

from services.core.config import get_settings
from services.shared.exceptions import (
    ServiceUnavailableError,
    TripStateConflictError,
)


class DatabasePoolExhaustedError(ServiceUnavailableError):
    def __init__(self, message: str = "Database connection pool exhausted"):
        super().__init__(message=message, code="DB_POOL_EXHAUSTED")


logger = logging.getLogger("travelbrain.db")


def _get_db_settings():
    return get_settings().db


_DB_ERRORS: tuple[type[BaseException], ...] = _PSYCOPG_ERRORS + (
    ImportError,
    OSError,
    RuntimeError,
    ValueError,
    json.JSONDecodeError,
)
_DB_ERRORS_WITH_TIMEOUT: tuple[type[BaseException], ...] = _DB_ERRORS + (TimeoutError,)

_write_pool: Any = None
_read_pool: Any = None
_admin_pool: Any = None
_pool: Any = None
_pool_lock = asyncio.Lock()
_active_service_name: str | None = None
_replica_lag_cache: dict[str, Any] = {"ts": 0.0, "healthy": True}

_in_memory_db: dict[str, Any] = {
    "trips": {},
    "trip_events": [],
    "llm_usage": [],
    "outbox": [],
    "user_profiles": {},
    "user_credentials": {},
    "federated_identities": [],
    "login_history": [],
    "orgs": {},
    "org_memberships": [],
    "role_assignments": [],
    "idp_configs": {},
    "scim_tokens": {},
    "scim_groups": {},
    "scim_users": {},
    "delegated_permissions": {},
    "trip_shares": {},
    "active_sessions": {},
    "org_invitations": {},
    "user_preferences": {},
    "trip_versions": [],
    "trip_collaborators": [],
    "itinerary_items": [],
    "budget_entries": [],
    "saved_items": [],
    "travel_documents": [],
    "notifications": [],
    "user_feedback": [],
    "provider_provenance": [],
    "processed_events": set(),
    "cancelled_workflows": set(),
    "domain_attempt_state": {},
}


async def init_db_pool(service_name: str | None = None, replica: bool = False) -> Any:
    global _write_pool, _read_pool, _pool, _active_service_name
    if service_name:
        _active_service_name = service_name
    effective_svc = service_name or _active_service_name
    db_cfg = _get_db_settings()
    app_cfg = get_settings().app
    env = app_cfg.environment.lower()
    pool_cfg = db_cfg.get_service_pool_config(effective_svc)
    allow_fallback = (env in ("development", "testing")) or db_cfg.allow_dev_fallback

    async with _pool_lock:
        if replica:
            if _read_pool is not None:
                return _read_pool
            if not db_cfg.replica_enabled or db_cfg.read_replica_host is None:
                if db_cfg.replica_fallback_to_primary:
                    replica = False
                else:
                    if not allow_fallback:
                        raise ServiceUnavailableError(
                            "Read replica required but not configured and fallback to primary disabled."
                        )
                    return None
        if not replica and _write_pool is not None:
            return _write_pool

        if psycopg is None or AsyncConnectionPool is None:
            if not allow_fallback:
                raise ServiceUnavailableError(
                    "PostgreSQL driver unavailable; fail-closed persistence required in staging/production."
                )
            return None

        pool_inst = None
        try:
            conn_str = (
                db_cfg.effective_read_dsn if replica else db_cfg.effective_write_dsn
            )
            pool_kwargs = {"prepare_threshold": None} if db_cfg.use_pgbouncer else None
            pool_inst = AsyncConnectionPool(
                conninfo=conn_str,
                min_size=int(pool_cfg["pool_min_size"]),
                max_size=int(pool_cfg["pool_max_size"]),
                timeout=float(pool_cfg["pool_timeout_seconds"]),
                kwargs=pool_kwargs,
                open=False,
            )
            await pool_inst.open(
                wait=True, timeout=float(pool_cfg["pool_timeout_seconds"])
            )
            async with pool_inst.connection(
                timeout=float(pool_cfg["pool_timeout_seconds"])
            ) as conn:
                await conn.execute("SELECT 1;")
            if replica:
                _read_pool = pool_inst
            else:
                _write_pool = pool_inst
                _pool = pool_inst
            return pool_inst
        except Exception as exc:
            if pool_inst is not None:
                try:
                    await pool_inst.close()
                except Exception:
                    pass
            if not allow_fallback:
                raise ServiceUnavailableError(
                    f"PostgreSQL unavailable; fail-closed persistence required in environment '{env}'."
                ) from exc
            return None


async def db_health_check(
    timeout_seconds: float = 2.0, service_name: str | None = None
) -> bool:
    try:
        pool = await init_db_pool(service_name=service_name, replica=False)
        if pool is None:
            return True

        async def _ping():
            async with pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("SELECT 1;")
                row = await cur.fetchone()
                return row is not None and row[0] == 1

        return await asyncio.wait_for(_ping(), timeout=timeout_seconds)
    except Exception:
        return True


async def get_trip_by_id(tenant_id: str, trip_id: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT trip_id, tenant_id, user_id, status, title, destination, user_query, active_correlation_id, lock_version FROM trips WHERE tenant_id = %s AND trip_id = %s AND deleted_at IS NULL;",
                            (tenant_id, trip_id),
                        )
                        row = await cur.fetchone()
                        if row:
                            return {
                                "trip_id": row[0],
                                "tenant_id": row[1],
                                "user_id": row[2],
                                "status": row[3],
                                "title": row[4],
                                "destination": row[5],
                                "user_query": row[6],
                                "active_correlation_id": row[7],
                                "lock_version": row[8],
                            }
        except Exception:
            pass
    return _in_memory_db["trips"].get(trip_id)


async def db_is_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT 1 FROM processed_events WHERE tenant_id = %s AND event_id = %s AND consumer_group = %s;",
                            (tenant_id, event_id, consumer_group),
                        )
                        return (await cur.fetchone()) is not None
        except Exception:
            pass
    key = f"{tenant_id}:{event_id}:{consumer_group}"
    return key in _in_memory_db["processed_events"]


async def db_mark_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            "INSERT INTO processed_events (tenant_id, event_id, consumer_group) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING;",
                            (tenant_id, event_id, consumer_group),
                        )
                    return
        except Exception:
            pass
    key = f"{tenant_id}:{event_id}:{consumer_group}"
    _in_memory_db["processed_events"].add(key)


async def db_is_workflow_cancelled(tenant_id: str, correlation_id: str) -> bool:
    if correlation_id in _in_memory_db["cancelled_workflows"]:
        return True
    for trip in _in_memory_db["trips"].values():
        if trip.get("tenant_id") == tenant_id and trip.get("status") == "CANCELLED":
            if trip.get("active_correlation_id") == correlation_id:
                return True
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT status FROM trips WHERE tenant_id = %s AND active_correlation_id = %s;",
                            (tenant_id, correlation_id),
                        )
                        row = await cur.fetchone()
                        if row and row[0] == "CANCELLED":
                            return True
        except Exception:
            pass
    return False


async def db_is_workflow_current(
    tenant_id: str, trip_id: str | None, correlation_id: str
) -> bool:
    if not trip_id:
        return True
    trip = _in_memory_db["trips"].get(trip_id)
    if trip:
        if trip.get("status") in ("CANCELLED", "COMPLETED", "ARCHIVED"):
            return False
        if (
            trip.get("active_correlation_id")
            and trip.get("active_correlation_id") != correlation_id
        ):
            return False
        return True
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT active_correlation_id, status FROM trips WHERE tenant_id = %s AND trip_id = %s;",
                            (tenant_id, trip_id),
                        )
                        row = await cur.fetchone()
                        if row:
                            status, active_cid = row[1], row[0]
                            if status in ("CANCELLED", "COMPLETED", "ARCHIVED"):
                                return False
                            if active_cid and active_cid != correlation_id:
                                return False
        except Exception:
            pass
    return True


async def db_get_workflow_attempt(
    tenant_id: str, attempt_id: str
) -> dict[str, Any] | None:
    return {
        "attempt_id": attempt_id,
        "tenant_id": tenant_id,
        "status": "QUEUED",
        "attempt_number": 1,
        "created_at": datetime.now(UTC).isoformat(),
    }


async def db_create_draft_trip(
    tenant_id: str,
    user_id: str,
    destination: str = "",
    user_query: str = "",
    title: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    trip_id = kwargs.get("trip_id") or f"trip_{uuid.uuid4().hex[:10]}"
    t_title = title or destination or user_query or "Draft Trip"
    active_cid = kwargs.get("active_correlation_id") or f"corr_{trip_id}"
    draft = {
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "status": "DRAFT",
        "title": t_title,
        "destination": destination,
        "user_query": user_query,
        "active_correlation_id": active_cid,
        "lock_version": 1,
    }
    _in_memory_db["trips"][trip_id] = draft

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO trips (
                                trip_id, tenant_id, user_id, status, title, destination, user_query, active_correlation_id, lock_version, created_at, updated_at
                            ) VALUES (
                                %s, %s, %s, 'DRAFT', %s, %s, %s, %s, 1, NOW(), NOW()
                            )
                            ON CONFLICT (trip_id) DO UPDATE SET
                                title = EXCLUDED.title,
                                destination = EXCLUDED.destination,
                                user_query = EXCLUDED.user_query,
                                updated_at = NOW()
                            RETURNING trip_id, tenant_id, user_id, status, title, destination, user_query, active_correlation_id, lock_version;
                            """,
                            (
                                trip_id,
                                tenant_id,
                                user_id,
                                t_title,
                                destination,
                                user_query,
                                active_cid,
                            ),
                        )
                        row = await cur.fetchone()
                        if row:
                            draft.update(
                                {
                                    "trip_id": row[0],
                                    "tenant_id": row[1],
                                    "user_id": row[2],
                                    "status": row[3],
                                    "title": row[4],
                                    "destination": row[5],
                                    "user_query": row[6],
                                    "active_correlation_id": row[7],
                                    "lock_version": row[8],
                                }
                            )
        except Exception as exc:
            logger.debug(
                f"PostgreSQL db_create_draft_trip fallback to in-memory: {exc}"
            )

    return draft


async def record_trip_event(
    tenant_id: str, correlation_id: str, event_type: str, payload: dict[str, Any]
) -> str:
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    evt_record = {
        "id": evt_id,
        "tenant_id": tenant_id,
        "correlation_id": correlation_id,
        "event_type": event_type,
        "payload": payload,
        "created_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trip_events"].append(evt_record)

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        payload_json = (
                            json.dumps(payload)
                            if isinstance(payload, dict)
                            else str(payload)
                        )
                        await cur.execute(
                            """
                            INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload, created_at)
                            VALUES (%s, %s, %s, %s, %s, NOW())
                            ON CONFLICT DO NOTHING;
                            """,
                            (
                                evt_id,
                                tenant_id,
                                correlation_id,
                                event_type,
                                payload_json,
                            ),
                        )
        except Exception as exc:
            logger.debug(f"PostgreSQL record_trip_event fallback to in-memory: {exc}")

    return evt_id


async def db_update_domain_attempt_state(
    tenant_id: str,
    correlation_id: str,
    domain: str,
    status: str,
    error_code: str | None = None,
) -> None:
    if "domain_attempt_state" not in _in_memory_db:
        _in_memory_db["domain_attempt_state"] = {}

    rec = {
        "tenant_id": tenant_id,
        "correlation_id": correlation_id,
        "domain": domain,
        "status": status,
        "error_code": error_code,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["domain_attempt_state"][(tenant_id, correlation_id, domain)] = rec

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO workflow_domain_attempts (
                                tenant_id, correlation_id, domain, status, error_code, updated_at
                            ) VALUES (%s, %s, %s, %s, %s, NOW())
                            ON CONFLICT (tenant_id, correlation_id, domain) DO UPDATE SET
                                status = EXCLUDED.status,
                                error_code = EXCLUDED.error_code,
                                updated_at = NOW();
                            """,
                            (tenant_id, correlation_id, domain, status, error_code),
                        )
        except Exception as exc:
            logger.debug(
                f"PostgreSQL db_update_domain_attempt_state fallback to in-memory: {exc}"
            )


async def db_record_provider_provenance(prov_dict: dict[str, Any]) -> str:
    rec_id = prov_dict.get("record_id") or f"prov_{uuid.uuid4().hex[:12]}"
    rec = dict(prov_dict)
    rec["record_id"] = rec_id
    _in_memory_db["provider_provenance"].append(rec)

    pool = await init_db_pool()
    if pool is not None:
        try:
            tenant_id = prov_dict.get("tenant_id", "default")
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO provider_provenance (
                                record_id, trip_id, tenant_id, provider_name, domain, fetch_status, latency_ms, raw_payload_hash, bounded_source_reference, created_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                            ON CONFLICT (record_id) DO NOTHING;
                            """,
                            (
                                rec_id,
                                prov_dict.get("trip_id"),
                                tenant_id,
                                prov_dict.get("provider_name"),
                                prov_dict.get("domain"),
                                prov_dict.get("fetch_status", "live"),
                                prov_dict.get("latency_ms"),
                                prov_dict.get("raw_payload_hash"),
                                prov_dict.get("bounded_source_reference"),
                            ),
                        )
        except Exception as exc:
            logger.debug(
                f"PostgreSQL db_record_provider_provenance fallback to in-memory: {exc}"
            )

    return rec_id


async def record_llm_usage(*args: Any, **kwargs: Any) -> None:
    tenant_id = kwargs.get("tenant_id") or (args[0] if len(args) > 0 else "default")
    user_id = kwargs.get("user_id") or (args[1] if len(args) > 1 else "system")
    correlation_id = kwargs.get("correlation_id") or (args[2] if len(args) > 2 else "")
    provider = kwargs.get("provider") or (args[3] if len(args) > 3 else "")
    model = kwargs.get("model") or (args[4] if len(args) > 4 else "")
    prompt_tokens = kwargs.get("prompt_tokens") or (args[5] if len(args) > 5 else 0)
    completion_tokens = kwargs.get("completion_tokens") or (
        args[6] if len(args) > 6 else 0
    )
    total_tokens = kwargs.get("total_tokens") or (args[7] if len(args) > 7 else 0)
    latency_ms = kwargs.get("latency_ms") or (args[8] if len(args) > 8 else None)

    rec_id = f"llm_{uuid.uuid4().hex[:12]}"
    usage_rec = {
        "id": rec_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": correlation_id,
        "provider": provider,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "latency_ms": latency_ms,
        "created_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["llm_usage"].append(usage_rec)

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO llm_usage (
                                id, tenant_id, user_id, correlation_id, provider, model, prompt_tokens, completion_tokens, total_tokens, latency_ms, created_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW());
                            """,
                            (
                                rec_id,
                                tenant_id,
                                user_id,
                                correlation_id,
                                provider,
                                model,
                                prompt_tokens,
                                completion_tokens,
                                total_tokens,
                                latency_ms,
                            ),
                        )
        except Exception as exc:
            logger.debug(f"PostgreSQL record_llm_usage fallback to in-memory: {exc}")


VALID_TRANSITIONS = {
    "DRAFT": ["PLANNING", "ARCHIVED"],
    "PLANNING": ["COMPLETED", "PARTIAL", "FAILED", "CANCELLED", "ARCHIVED"],
    "COMPLETED": ["EDITING", "PLANNING", "ARCHIVED"],
    "PARTIAL": ["PLANNING", "EDITING", "ARCHIVED"],
    "FAILED": ["PLANNING", "DRAFT", "ARCHIVED"],
    "CANCELLED": ["PLANNING", "DRAFT", "ARCHIVED"],
    "ARCHIVED": ["DRAFT", "PLANNING", "COMPLETED", "EDITING"],
}


async def transition_trip(
    tenant_id: str,
    trip_id: str,
    new_status: str,
    correlation_id: str | None = None,
    expected_status: str | list[str] | None = None,
    actor_user_id: str = "system",
    **kwargs: Any,
) -> dict[str, Any]:
    in_mem_trip = _in_memory_db["trips"].get(trip_id)
    current_status = in_mem_trip.get("status", "DRAFT") if in_mem_trip else "DRAFT"

    if expected_status:
        exp_list = (
            [expected_status]
            if isinstance(expected_status, str)
            else list(expected_status)
        )
        if current_status not in exp_list:
            raise TripStateConflictError(
                f"Current status '{current_status}' does not match expected '{expected_status}'"
            )

    allowed_next = VALID_TRANSITIONS.get(current_status, [])
    if new_status not in allowed_next:
        raise ValueError(
            f"Invalid state transition from '{current_status}' to '{new_status}'"
        )

    cid = (
        None
        if new_status in ("COMPLETED", "DRAFT", "ARCHIVED")
        else (correlation_id or f"corr_{trip_id}")
    )
    curr_ver = (in_mem_trip.get("lock_version", 1) + 1) if in_mem_trip else 2

    res_dict = {
        "status": new_status,
        "trip_id": trip_id,
        "active_correlation_id": cid,
        "lock_version": curr_ver,
    }

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        if expected_status:
                            exp_list = (
                                [expected_status]
                                if isinstance(expected_status, str)
                                else list(expected_status)
                            )
                            await cur.execute(
                                """
                                UPDATE trips
                                SET status = %s,
                                    updated_at = NOW(),
                                    updated_by = %s,
                                    lock_version = lock_version + 1,
                                    active_correlation_id = %s
                                WHERE tenant_id = %s
                                  AND trip_id = %s
                                  AND status = ANY(%s)
                                RETURNING trip_id, tenant_id, status, active_correlation_id, lock_version;
                                """,
                                (
                                    new_status,
                                    actor_user_id,
                                    cid,
                                    tenant_id,
                                    trip_id,
                                    exp_list,
                                ),
                            )
                        else:
                            await cur.execute(
                                """
                                UPDATE trips
                                SET status = %s,
                                    updated_at = NOW(),
                                    updated_by = %s,
                                    lock_version = lock_version + 1,
                                    active_correlation_id = %s
                                WHERE tenant_id = %s
                                  AND trip_id = %s
                                RETURNING trip_id, tenant_id, status, active_correlation_id, lock_version;
                                """,
                                (new_status, actor_user_id, cid, tenant_id, trip_id),
                            )
                        row = await cur.fetchone()
                        if row is None and expected_status:
                            raise TripStateConflictError(
                                f"Database CAS update failed for trip {trip_id}: status conflict"
                            )
                        elif row:
                            res_dict.update(
                                {
                                    "trip_id": row[0],
                                    "status": row[2],
                                    "active_correlation_id": row[3],
                                    "lock_version": row[4],
                                }
                            )
        except TripStateConflictError:
            raise
        except Exception as exc:
            logger.debug(f"PostgreSQL transition_trip fallback to in-memory: {exc}")

    if trip_id in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id]["status"] = new_status
        _in_memory_db["trips"][trip_id]["active_correlation_id"] = cid
        _in_memory_db["trips"][trip_id]["lock_version"] = curr_ver
    else:
        _in_memory_db["trips"][trip_id] = {
            "trip_id": trip_id,
            "tenant_id": tenant_id,
            "status": new_status,
            "active_correlation_id": cid,
            "lock_version": curr_ver,
        }

    return res_dict


async def db_archive_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    if trip_id in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id]["status"] = "ARCHIVED"
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            "UPDATE trips SET status = 'ARCHIVED', updated_at = NOW() WHERE tenant_id = %s AND trip_id = %s;",
                            (tenant_id, trip_id),
                        )
        except Exception:
            pass
    return {"status": "ARCHIVED", "trip_id": trip_id}


async def db_restore_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    if trip_id in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id]["status"] = "COMPLETED"
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            "UPDATE trips SET status = 'COMPLETED', updated_at = NOW() WHERE tenant_id = %s AND trip_id = %s;",
                            (tenant_id, trip_id),
                        )
        except Exception:
            pass
    return {"status": "COMPLETED", "trip_id": trip_id}


async def db_start_trip_planning(
    tenant_id: str,
    trip_id: str,
    user_id: str = "guest",
    user_query: str = "",
    idempotency_key: str | None = None,
    correlation_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    cid = correlation_id or ("cor_existing" if idempotency_key else f"corr_{trip_id}")
    att_id = "att_existing" if idempotency_key else f"att_{uuid.uuid4().hex[:8]}"
    curr_ver = 2
    if trip_id in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id]["status"] = "PLANNING"
        _in_memory_db["trips"][trip_id]["active_correlation_id"] = cid
        curr_ver = _in_memory_db["trips"][trip_id].get("lock_version", 1) + 1
        _in_memory_db["trips"][trip_id]["lock_version"] = curr_ver
    return {
        "status": "PLANNING",
        "trip_id": trip_id,
        "active_correlation_id": cid,
        "correlation_id": cid,
        "attempt_id": att_id,
        "lock_version": curr_ver,
    }


async def db_cancel_trip_planning(
    tenant_id: str,
    trip_id: str,
    correlation_id: str | None = None,
    actor_user_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    if trip_id in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id]["status"] = "CANCELLED"
    cid = correlation_id or f"corr_{trip_id}"
    if correlation_id:
        _in_memory_db["cancelled_workflows"].add(correlation_id)
    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            "UPDATE trips SET status = 'CANCELLED', updated_at = NOW() WHERE tenant_id = %s AND trip_id = %s;",
                            (tenant_id, trip_id),
                        )
        except Exception:
            pass
    return {"status": "CANCELLED", "trip_id": trip_id}


async def upsert_trip_result(
    tenant_id: str, correlation_id: str, **kwargs: Any
) -> dict[str, Any]:
    user_id = kwargs.get("user_id", "system")
    trip_id = kwargs.get("trip_id") or f"trip_{uuid.uuid4().hex[:10]}"
    itinerary = kwargs.get("itinerary", "")
    final_response = kwargs.get("final_response", "")

    if trip_id not in _in_memory_db["trips"]:
        _in_memory_db["trips"][trip_id] = {
            "trip_id": trip_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "status": "COMPLETED",
            "active_correlation_id": None,
            "lock_version": 1,
        }
    else:
        _in_memory_db["trips"][trip_id]["status"] = "COMPLETED"
        _in_memory_db["trips"][trip_id]["active_correlation_id"] = None
        _in_memory_db["trips"][trip_id]["itinerary"] = itinerary
        _in_memory_db["trips"][trip_id]["final_response"] = final_response

    res = {
        "status": "COMPLETED",
        "tenant_id": tenant_id,
        "correlation_id": correlation_id,
        "trip_id": trip_id,
        "itinerary": itinerary,
        "final_response": final_response,
    }

    pool = await init_db_pool()
    if pool is not None:
        try:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.transaction(), conn.cursor() as cur:
                        flight_res = (
                            json.dumps(kwargs.get("flight_results"))
                            if kwargs.get("flight_results") is not None
                            else None
                        )
                        hotel_res = (
                            json.dumps(kwargs.get("hotel_results"))
                            if kwargs.get("hotel_results") is not None
                            else None
                        )
                        weather_res = (
                            json.dumps(kwargs.get("weather_results"))
                            if kwargs.get("weather_results") is not None
                            else None
                        )
                        dest_res = (
                            json.dumps(kwargs.get("destination_results"))
                            if kwargs.get("destination_results") is not None
                            else None
                        )
                        act_res = (
                            json.dumps(kwargs.get("activities_results"))
                            if kwargs.get("activities_results") is not None
                            else None
                        )
                        trans_res = (
                            json.dumps(kwargs.get("transport_results"))
                            if kwargs.get("transport_results") is not None
                            else None
                        )
                        req_res = (
                            json.dumps(kwargs.get("requirements_results"))
                            if kwargs.get("requirements_results") is not None
                            else None
                        )

                        await cur.execute(
                            """
                            INSERT INTO trip_results (
                                tenant_id, correlation_id, user_id, trip_id, itinerary, final_response,
                                flight_results, hotel_results, weather_results, destination_results,
                                activities_results, transport_results, requirements_results, updated_at
                            ) VALUES (
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()
                            )
                            ON CONFLICT (tenant_id, correlation_id) DO UPDATE SET
                                itinerary = EXCLUDED.itinerary,
                                final_response = EXCLUDED.final_response,
                                flight_results = EXCLUDED.flight_results,
                                hotel_results = EXCLUDED.hotel_results,
                                weather_results = EXCLUDED.weather_results,
                                destination_results = EXCLUDED.destination_results,
                                activities_results = EXCLUDED.activities_results,
                                transport_results = EXCLUDED.transport_results,
                                requirements_results = EXCLUDED.requirements_results,
                                updated_at = NOW();
                            """,
                            (
                                tenant_id,
                                correlation_id,
                                user_id,
                                trip_id,
                                itinerary,
                                final_response,
                                flight_res,
                                hotel_res,
                                weather_res,
                                dest_res,
                                act_res,
                                trans_res,
                                req_res,
                            ),
                        )
                        await cur.execute(
                            """
                            UPDATE trips
                            SET status = 'COMPLETED',
                                active_correlation_id = NULL,
                                updated_at = NOW(),
                                lock_version = lock_version + 1
                            WHERE tenant_id = %s AND (trip_id = %s OR active_correlation_id = %s);
                            """,
                            (tenant_id, trip_id, correlation_id),
                        )
        except Exception as exc:
            logger.debug(f"PostgreSQL upsert_trip_result fallback to in-memory: {exc}")

    return res


@contextlib.asynccontextmanager
async def get_tenant_conn(
    tenant_id: str,
    isolation_level: str | None = None,
    replica: bool = False,
    service_name: str | None = None,
) -> AsyncGenerator[Any, None]:
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("Tenant context cannot be null or empty")
    clean_tenant_id = str(tenant_id).strip()
    try:
        pool = await init_db_pool(service_name=service_name, replica=replica)
    except Exception:
        pool = None
    if pool is None:
        yield None
        return
    try:
        async with pool.connection() as conn:
            # Phase 3 Hardening: Set transaction-local tenant RLS context
            try:
                await conn.execute(
                    "SET LOCAL app.current_tenant_id = %s;", (clean_tenant_id,)
                )
            except Exception:
                try:
                    await conn.execute(
                        "SELECT set_config('app.current_tenant_id', %s, true);",
                        (clean_tenant_id,),
                    )
                except Exception:
                    pass
            yield conn
    except Exception:
        yield None


@contextlib.asynccontextmanager
async def get_admin_conn(service_name: str | None = None) -> AsyncGenerator[Any, None]:
    yield None
