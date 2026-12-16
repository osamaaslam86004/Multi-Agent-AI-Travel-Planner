"""
Postgres Database connection pool management, tenant RLS context setting,
and transactional operations for trips, append-only event audit, LLM usage ledger, outbox,
and Phase 2 identity schema persistence.
"""

import asyncio
import contextlib
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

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
from services.core.config import get_settings
from services.shared.exceptions import (
    AuthorizationError,
    NotFoundError,
    ServiceUnavailableError,
    TripStateConflictError,
)


class DatabasePoolExhaustedError(ServiceUnavailableError):
    """Raised when the database connection pool is exhausted or times out."""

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
_REPLICATION_LAG_ERRORS: tuple[type[BaseException], ...] = _DB_ERRORS + (
    TimeoutError,
    RuntimeError,
    ValueError,
    TypeError,
    OSError,
    AttributeError,
    KeyError,
)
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
    "ai_generation_records": [],
    "provider_usage": [],
    "provider_quality_observations": [],
}


async def init_db_pool(service_name: str | None = None, replica: bool = False) -> Any:
    global _write_pool, _read_pool, _pool, _active_service_name
    if service_name:
        _active_service_name = service_name
    effective_svc = service_name or _active_service_name
    db_cfg = _get_db_settings()
    app_cfg = get_settings().app
    env = os.getenv("APP_ENV", app_cfg.environment).lower()
    pool_cfg = db_cfg.get_service_pool_config(effective_svc)
    allow_fallback = env == "testing" or (
        env == "development" and db_cfg.allow_dev_fallback
    )
    async with _pool_lock:
        if replica:
            if _read_pool is not None:
                return _read_pool
            if not db_cfg.replica_enabled or db_cfg.read_replica_host is None:
                if db_cfg.replica_fallback_to_primary:
                    logger.info(
                        f"Read replica not configured or disabled for service '{effective_svc or 'default'}'. "
                        f"Falling back to primary write pool."
                    )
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
            try:
                await pool_inst.open(
                    wait=True, timeout=float(pool_cfg["pool_timeout_seconds"])
                )
            except PoolTimeout as exc:
                raise DatabasePoolExhaustedError(
                    f"PostgreSQL connection pool acquisition timeout ({'read-replica' if replica else 'primary'})"
                ) from exc
            async with pool_inst.connection(
                timeout=float(pool_cfg["pool_timeout_seconds"])
            ) as conn:
                await conn.execute("SELECT 1;")
            if replica:
                _read_pool = pool_inst
                logger.info(
                    f"Initialized Postgres READ replica connection pool for service '{effective_svc or 'default'}' "
                    f"(min={pool_cfg['pool_min_size']}, max={pool_cfg['pool_max_size']}, "
                    f"timeout={pool_cfg['pool_timeout_seconds']}s)."
                )
            else:
                _write_pool = pool_inst
                _pool = pool_inst
                logger.info(
                    f"Initialized Postgres PRIMARY connection pool for service '{effective_svc or 'default'}' "
                    f"(min={pool_cfg['pool_min_size']}, max={pool_cfg['pool_max_size']}, "
                    f"timeout={pool_cfg['pool_timeout_seconds']}s)."
                )
            try:
                from services.core.lifecycle.teardown import get_teardown_registry

                get_teardown_registry().register("db_pool", close_db_pool)
            except (RuntimeError, ValueError, AttributeError, TypeError) as exc:
                logger.debug(f"Failed registering db_pool: {exc}")
            return pool_inst
        except DatabasePoolExhaustedError:
            if pool_inst is not None:
                try:
                    await pool_inst.close()
                except (RuntimeError, ValueError, OSError, AttributeError):
                    logger.debug("Error closing pool instance")
            raise
        except Exception as exc:
            if pool_inst is not None:
                try:
                    await pool_inst.close()
                except (RuntimeError, ValueError, OSError, AttributeError):
                    logger.debug(f"Error closing pool instance on fallback: {exc}")
            if replica and db_cfg.replica_fallback_to_primary:
                logger.warning(
                    f"Read replica pool initialization failed: {exc}. Explicitly falling back to primary write pool."
                )
                return await _init_primary_pool_unlocked(
                    effective_svc, db_cfg, pool_cfg, env, allow_fallback
                )
            if not allow_fallback:
                logger.exception(
                    "PostgreSQL pool initialization failed; refusing fallback in environment '%s'",
                    env,
                )
                raise ServiceUnavailableError(
                    f"PostgreSQL unavailable; fail-closed persistence required in environment '{env}'."
                ) from exc
            logger.warning(
                "Postgres pool initialization failed: %s. Controlled development-only memory fallback active.",
                exc,
            )
            return None


async def _init_primary_pool_unlocked(
    effective_svc: str | None,
    db_cfg: Any,
    pool_cfg: dict[str, Any],
    env: str,
    allow_fallback: bool,
) -> Any:
    global _write_pool, _pool
    if _write_pool is not None:
        return _write_pool
    pool_inst = None
    try:
        pool_kwargs = {"prepare_threshold": None} if db_cfg.use_pgbouncer else None
        pool_inst = AsyncConnectionPool(
            conninfo=db_cfg.effective_write_dsn,
            min_size=int(pool_cfg["pool_min_size"]),
            max_size=int(pool_cfg["pool_max_size"]),
            timeout=float(pool_cfg["pool_timeout_seconds"]),
            kwargs=pool_kwargs,
            open=False,
        )
        await pool_inst.open(wait=True, timeout=float(pool_cfg["pool_timeout_seconds"]))
        async with pool_inst.connection(
            timeout=float(pool_cfg["pool_timeout_seconds"])
        ) as conn:
            await conn.execute("SELECT 1;")
        _write_pool = pool_inst
        _pool = pool_inst
        return pool_inst
    except PoolTimeout as exc:
        if pool_inst is not None:
            try:
                await pool_inst.close()
            except (RuntimeError, ValueError, OSError, AttributeError):
                logger.debug("Error closing primary pool instance after pool timeout")
        raise DatabasePoolExhaustedError(
            "Primary database pool could not acquire a startup connection"
        ) from exc
    except Exception as exc:
        if pool_inst is not None:
            try:
                await pool_inst.close()
            except (RuntimeError, ValueError, OSError, AttributeError):
                logger.debug(f"Error closing primary pool instance: {exc}")
        if not allow_fallback:
            raise ServiceUnavailableError(
                f"PostgreSQL unavailable; fail-closed persistence required in environment '{env}'."
            ) from exc
        return None


async def init_admin_pool(service_name: str | None = None) -> Any:
    global _admin_pool
    db_cfg = _get_db_settings()
    if not db_cfg.admin_user or not db_cfg.admin_password:
        env = get_settings().app.environment.lower()
        if env in ("production", "staging"):
            raise ServiceUnavailableError(
                "Dedicated PostgreSQL admin credentials are required for cross-tenant maintenance"
            )
        return await init_db_pool(service_name=service_name, replica=False)
    if _admin_pool is not None:
        return _admin_pool
    pool_cfg = db_cfg.get_service_pool_config(service_name or _active_service_name)
    pool_inst = AsyncConnectionPool(
        conninfo=db_cfg.admin_dsn,
        min_size=1,
        max_size=int(pool_cfg["pool_max_size"]),
        timeout=float(pool_cfg["pool_timeout_seconds"]),
        kwargs={"prepare_threshold": None} if db_cfg.use_pgbouncer else None,
        open=False,
    )
    try:
        await pool_inst.open(wait=True, timeout=float(pool_cfg["pool_timeout_seconds"]))
        env = get_settings().app.environment.lower()
        if env in ("production", "staging"):
            async with (
                pool_inst.connection(
                    timeout=float(pool_cfg["pool_timeout_seconds"])
                ) as conn,
                conn.cursor() as cur,
            ):
                await cur.execute(
                    "SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user;"
                )
                role = await cur.fetchone()
                if not role or not role[0]:
                    raise ServiceUnavailableError(
                        "PostgreSQL admin role must have BYPASSRLS for cross-tenant maintenance"
                    )
    except PoolTimeout as exc:
        await pool_inst.close()
        raise DatabasePoolExhaustedError(
            "PostgreSQL admin pool exhausted during startup"
        ) from exc
    except Exception:
        await pool_inst.close()
        raise
    _admin_pool = pool_inst
    return _admin_pool


async def close_db_pool() -> None:
    global _write_pool, _read_pool, _admin_pool, _pool
    for p in (_write_pool, _read_pool, _admin_pool):
        if p is not None:
            try:
                await p.close()
            except _DB_ERRORS as exc:
                logger.debug(f"Error closing Postgres pool: {exc}")
    _write_pool = None
    _read_pool = None
    _admin_pool = None
    _pool = None


async def _is_replica_lag_acceptable(service_name: str | None = None) -> bool:
    now = time.time()
    if now - _replica_lag_cache["ts"] < 10.0:
        return bool(_replica_lag_cache["healthy"])
    db_cfg = _get_db_settings()
    try:
        res = await db_replication_lag_check(service_name=service_name)
        lag = res.get("lag_seconds")
        healthy = lag is None or float(lag) <= float(db_cfg.replica_max_lag_seconds)
    except (
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
    ) as exc:
        logger.debug(f"Replication lag check exception: {exc}")
        healthy = False
    _replica_lag_cache["ts"] = now
    _replica_lag_cache["healthy"] = healthy
    return healthy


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
    db_cfg = _get_db_settings()
    use_replica = replica
    if (
        use_replica
        and db_cfg.replica_enabled
        and db_cfg.read_replica_host
        and not await _is_replica_lag_acceptable(service_name)
    ):
        use_replica = False
    try:
        pool = await init_db_pool(service_name=service_name, replica=use_replica)
    except _DB_ERRORS_WITH_TIMEOUT as exc:
        if use_replica and db_cfg.replica_fallback_to_primary:
            logger.warning(f"Replica pool failed ({exc}); falling back to primary.")
            pool = await init_db_pool(service_name=service_name, replica=False)
        else:
            logger.warning(f"Database Unavailable: {exc}")
            raise ServiceUnavailableError(f"Database unavailable: {exc}") from exc
    if pool is None:
        env = get_settings().app.environment.lower()
        if env != "development" or not db_cfg.allow_dev_fallback:
            raise ServiceUnavailableError(
                "Database pool unavailable; refusing in-memory fallback"
            )
        yield None
        return
    pool_cfg = db_cfg.get_service_pool_config(service_name or _active_service_name)
    conn_timeout = float(pool_cfg["pool_timeout_seconds"])
    try:
        conn_cm = pool.connection(timeout=conn_timeout)
        conn = await conn_cm.__aenter__()
    except PoolTimeout as exc:
        if use_replica and db_cfg.replica_fallback_to_primary:
            try:
                pool = await init_db_pool(service_name=service_name, replica=False)
                if pool is None:
                    raise ServiceUnavailableError("Primary database pool unavailable")
                conn_cm = pool.connection(timeout=conn_timeout)
                conn = await conn_cm.__aenter__()
            except PoolTimeout as primary_exc:
                raise DatabasePoolExhaustedError(
                    "Primary database connection pool exhausted after replica fallback"
                ) from primary_exc
        else:
            raise DatabasePoolExhaustedError(
                "Database connection pool exhausted"
            ) from exc
    try:
        async with conn.transaction(), conn.cursor() as cur:
            if isolation_level:
                iso_clean = isolation_level.upper().strip()
                if iso_clean in (
                    "READ COMMITTED",
                    "REPEATABLE READ",
                    "SERIALIZABLE",
                ):
                    await cur.execute(f"SET TRANSACTION ISOLATION LEVEL {iso_clean};")
            stmt_ms = int(pool_cfg["statement_timeout_ms"])
            if stmt_ms > 0:
                await cur.execute(f"SET LOCAL statement_timeout = {stmt_ms};")
            await cur.execute("SELECT set_tenant_context(%s);", (clean_tenant_id,))
            yield conn
    finally:
        await conn_cm.__aexit__(None, None, None)


@contextlib.asynccontextmanager
async def get_db_connection(
    tenant_id: str,
    isolation_level: str = "READ COMMITTED",
    replica: bool = False,
    service_name: str | None = None,
) -> AsyncGenerator[Any, None]:
    """Context manager for acquiring tenant-isolated, transaction-configured database connections."""
    async with get_tenant_conn(
        tenant_id=tenant_id,
        isolation_level=isolation_level,
        replica=replica,
        service_name=service_name,
    ) as conn:
        yield conn


@contextlib.asynccontextmanager
async def get_admin_conn(
    service_name: str | None = None, statement_timeout_ms: int | None = None
) -> AsyncGenerator[Any, None]:
    """Context manager for administrative operations requiring cross-tenant database access."""
    try:
        pool = await init_admin_pool(service_name=service_name)
    except _DB_ERRORS_WITH_TIMEOUT as exc:
        logger.warning(f"Database Unavailable for Admin Context: {exc}")
        raise ServiceUnavailableError(f"Database unavailable: {exc}") from exc
    if pool is None:
        yield None
        return
    db_cfg = _get_db_settings()
    pool_cfg = db_cfg.get_service_pool_config(service_name or _active_service_name)
    conn_timeout = float(pool_cfg["pool_timeout_seconds"])
    try:
        conn_cm = pool.connection(timeout=conn_timeout)
        conn = await conn_cm.__aenter__()
    except PoolTimeout as exc:
        raise DatabasePoolExhaustedError("Database connection pool exhausted") from exc
    try:
        async with conn.transaction(), conn.cursor() as cur:
            stmt_ms = (
                statement_timeout_ms
                if statement_timeout_ms is not None
                else int(pool_cfg["statement_timeout_ms"])
            )
            if stmt_ms > 0:
                await cur.execute(f"SET LOCAL statement_timeout = {stmt_ms};")
            yield conn
    finally:
        await conn_cm.__aexit__(None, None, None)


async def db_health_check(
    timeout_seconds: float = 2.0, service_name: str | None = None
) -> bool:
    """Async database health check executing 'SELECT 1' against primary pool with timeout."""
    import asyncio

    try:
        pool = await init_db_pool(service_name=service_name, replica=False)
        if pool is None:
            return False

        async def _ping():
            async with pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("SELECT 1;")
                row = await cur.fetchone()
                return row is not None and row[0] == 1

        return await asyncio.wait_for(_ping(), timeout=timeout_seconds)
    except _DB_ERRORS_WITH_TIMEOUT as exc:
        logger.warning(f"Primary database health check failed: {exc}")
        return False


async def db_replica_health_check(
    timeout_seconds: float = 2.0, service_name: str | None = None
) -> bool:
    """Async database health check executing 'SELECT 1' against read-replica pool with timeout."""
    import asyncio

    try:
        pool = await init_db_pool(service_name=service_name, replica=True)
        if pool is None:
            return False

        async def _ping():
            async with pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("SELECT 1;")
                row = await cur.fetchone()
                return row is not None and row[0] == 1

        return await asyncio.wait_for(_ping(), timeout=timeout_seconds)
    except _DB_ERRORS_WITH_TIMEOUT as exc:
        logger.warning(f"Read-replica database health check failed: {exc}")
        return False


async def db_replication_lag_check(service_name: str | None = None) -> dict[str, Any]:
    """Check PostgreSQL replication lag in seconds if connected to replica."""
    import asyncio

    db_cfg = _get_db_settings()
    if not db_cfg.read_replica_host or not db_cfg.replica_enabled:
        return {"replica_active": False, "lag_seconds": 0.0, "status": "single_node"}
    try:
        pool = await init_db_pool(service_name=service_name, replica=True)
        if pool is None:
            return {
                "replica_active": False,
                "lag_seconds": None,
                "status": "replica_unavailable",
            }

        async def _check():
            async with pool.connection() as conn, conn.cursor() as cur:
                await cur.execute(
                    "SELECT pg_is_in_recovery(), EXTRACT(EPOCH FROM (now() - pg_last_xact_replay_timestamp()));"
                )
                row = await cur.fetchone()
                if row:
                    is_recovery, lag = row[0], row[1]
                    lag_sec = float(lag) if lag is not None else 0.0
                    return {
                        "replica_active": bool(is_recovery),
                        "lag_seconds": lag_sec,
                        "status": "healthy"
                        if lag_sec <= db_cfg.replica_max_lag_seconds
                        else "lagging",
                    }
                return {
                    "replica_active": False,
                    "lag_seconds": None,
                    "status": "unknown",
                }

        return await asyncio.wait_for(_check(), timeout=3.0)
    except _REPLICATION_LAG_ERRORS as exc:
        logger.warning(f"Replication lag check failed: {exc}")
        return {"replica_active": False, "lag_seconds": None, "status": "check_failed"}


def get_db_metrics() -> dict[str, Any]:
    """Return observational database pool and connection metrics without leaking secrets."""
    db_cfg = _get_db_settings()
    primary_status = "connected" if _write_pool is not None else "disconnected"
    replica_status = (
        "connected"
        if _read_pool is not None
        else (
            "fallback_to_primary"
            if db_cfg.replica_fallback_to_primary
            else "disconnected"
        )
    )
    primary_stats = {}
    if _write_pool is not None:
        try:
            stats = _write_pool.get_stats()
            primary_stats = {
                "pool_min": _write_pool.min_size,
                "pool_max": _write_pool.max_size,
                "requests_waiting": stats.get("requests_waiting", 0)
                if isinstance(stats, dict)
                else 0,
            }
        except (AttributeError, RuntimeError, ValueError, TypeError, KeyError):
            primary_stats = {
                "pool_min": db_cfg.pool_min_size,
                "pool_max": db_cfg.pool_max_size,
            }
    replica_stats = {}
    if _read_pool is not None:
        try:
            stats = _read_pool.get_stats()
            replica_stats = {
                "pool_min": _read_pool.min_size,
                "pool_max": _read_pool.max_size,
                "requests_waiting": stats.get("requests_waiting", 0)
                if isinstance(stats, dict)
                else 0,
            }
        except (AttributeError, RuntimeError, ValueError, TypeError, KeyError):
            replica_stats = {
                "pool_min": db_cfg.pool_min_size,
                "pool_max": db_cfg.pool_max_size,
            }
    return {
        "primary": {
            "status": primary_status,
            "host": db_cfg.host,
            "port": db_cfg.port,
            "pgbouncer": db_cfg.use_pgbouncer,
            "stats": primary_stats,
        },
        "read_replica": {
            "status": replica_status,
            "enabled": db_cfg.replica_enabled,
            "host": db_cfg.read_replica_host or db_cfg.host,
            "port": db_cfg.read_replica_port,
            "stats": replica_stats,
        },
    }


# --- User Profile & Credential Repository ---
async def db_get_user_by_email(
    email: str, tenant_id: str | None = None
) -> dict[str, Any] | None:
    email_clean = email.lower().strip()
    pool = await init_db_pool()
    if pool is not None:
        conn_ctx = get_tenant_conn(tenant_id) if tenant_id else get_admin_conn()
        async with conn_ctx as conn:
            if conn:
                async with conn.cursor() as cur:
                    if tenant_id:
                        await cur.execute(
                            "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                            "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                            "FROM user_profiles WHERE LOWER(email) = %s AND tenant_id = %s;",
                            (email_clean, tenant_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                            "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                            "FROM user_profiles WHERE LOWER(email) = %s;",
                            (email_clean,),
                        )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "user_id": row[0],
                            "tenant_id": row[1],
                            "org_id": row[2],
                            "email": row[3],
                            "display_name": row[4],
                            "avatar_url": row[5],
                            "bio": row[6],
                            "timezone": row[7],
                            "preferred_currency": row[8],
                            "status": row[9],
                            "roles": json.loads(row[10])
                            if isinstance(row[10], str)
                            else row[10],
                            "email_verified": row[11],
                            "mfa_enabled": row[12],
                            "deletion_requested_at": str(row[13]) if row[13] else None,
                            "deletion_scheduled_at": str(row[14]) if row[14] else None,
                            "created_at": str(row[15]),
                            "updated_at": str(row[16]),
                        }
                    return None
    for u in _in_memory_db["user_profiles"].values():
        if u.get("email", "").lower() == email_clean:
            if tenant_id and u.get("tenant_id") != tenant_id:
                continue
            return u
    return None


async def db_get_user_by_id(
    user_id: str, tenant_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        conn_ctx = get_tenant_conn(tenant_id) if tenant_id else get_admin_conn()
        async with conn_ctx as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                        "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                        "FROM user_profiles WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "user_id": row[0],
                            "tenant_id": row[1],
                            "org_id": row[2],
                            "email": row[3],
                            "display_name": row[4],
                            "avatar_url": row[5],
                            "bio": row[6],
                            "timezone": row[7],
                            "preferred_currency": row[8],
                            "status": row[9],
                            "roles": json.loads(row[10])
                            if isinstance(row[10], str)
                            else row[10],
                            "email_verified": row[11],
                            "mfa_enabled": row[12],
                            "deletion_requested_at": str(row[13]) if row[13] else None,
                            "deletion_scheduled_at": str(row[14]) if row[14] else None,
                            "created_at": str(row[15]),
                            "updated_at": str(row[16]),
                        }
                    return None
    return _in_memory_db["user_profiles"].get(user_id)


async def db_upsert_user_profile(user_dict: dict[str, Any]) -> None:
    user_id = user_dict["user_id"]
    tenant_id = user_dict.get("tenant_id", "default")
    email = user_dict["email"].lower().strip()
    display_name = user_dict.get("display_name")
    avatar_url = user_dict.get("avatar_url")
    bio = user_dict.get("bio")
    timezone = user_dict.get("timezone", "UTC")
    preferred_currency = user_dict.get("preferred_currency", "USD")
    status = user_dict.get("status", "active")
    roles = json.dumps(user_dict.get("roles", ["member"]))
    email_verified = user_dict.get("email_verified", False)
    mfa_enabled = user_dict.get("mfa_enabled", False)
    org_id = user_dict.get("org_id")
    del_req = user_dict.get("deletion_requested_at")
    del_sched = user_dict.get("deletion_scheduled_at")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_profiles (user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s) "
                        "ON CONFLICT (user_id) DO UPDATE SET "
                        "display_name = EXCLUDED.display_name, avatar_url = EXCLUDED.avatar_url, bio = EXCLUDED.bio, "
                        "timezone = EXCLUDED.timezone, preferred_currency = EXCLUDED.preferred_currency, status = EXCLUDED.status, "
                        "roles = EXCLUDED.roles, email_verified = EXCLUDED.email_verified, mfa_enabled = EXCLUDED.mfa_enabled, "
                        "org_id = COALESCE(EXCLUDED.org_id, user_profiles.org_id), tenant_id = EXCLUDED.tenant_id, deletion_requested_at = EXCLUDED.deletion_requested_at, deletion_scheduled_at = EXCLUDED.deletion_scheduled_at, "
                        "updated_at = NOW();",
                        (
                            user_id,
                            tenant_id,
                            org_id,
                            email,
                            display_name,
                            avatar_url,
                            bio,
                            timezone,
                            preferred_currency,
                            status,
                            roles,
                            email_verified,
                            mfa_enabled,
                            del_req,
                            del_sched,
                        ),
                    )
                return
    _in_memory_db["user_profiles"][user_id] = user_dict


async def db_save_user_password(user_id: str, password_hash: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s) "
                        "ON CONFLICT (user_id) DO UPDATE SET password_hash = EXCLUDED.password_hash, updated_at = NOW();",
                        (user_id, password_hash),
                    )
                return
    _in_memory_db["user_credentials"][user_id] = password_hash


async def db_get_user_password(user_id: str) -> str | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT password_hash FROM user_credentials WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return row[0]
                    return None
    return _in_memory_db["user_credentials"].get(user_id)


# --- Federated Identities Repository ---
async def db_link_federated_identity(
    user_id: str,
    provider: str,
    issuer: str,
    sub: str,
    email: str | None = None,
    email_verified: bool = False,
) -> str:
    fed_id = f"fed_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO federated_identities (id, user_id, provider, issuer, sub, email, email_verified) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (provider, issuer, sub) DO UPDATE SET email = EXCLUDED.email, email_verified = EXCLUDED.email_verified;",
                        (fed_id, user_id, provider, issuer, sub, email, email_verified),
                    )
                return fed_id
    _in_memory_db["federated_identities"].append(
        {
            "id": fed_id,
            "user_id": user_id,
            "provider": provider,
            "issuer": issuer,
            "sub": sub,
            "email": email,
            "email_verified": email_verified,
        }
    )
    return fed_id


async def db_unlink_federated_identity(user_id: str, provider: str) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM federated_identities WHERE user_id = %s AND provider = %s;",
                        (user_id, provider),
                    )
                    return cur.rowcount
    before = len(_in_memory_db["federated_identities"])
    _in_memory_db["federated_identities"] = [
        f
        for f in _in_memory_db["federated_identities"]
        if not (f.get("user_id") == user_id and f.get("provider") == provider)
    ]
    return before - len(_in_memory_db["federated_identities"])


async def db_get_federated_identity(
    provider: str, issuer: str, sub: str
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, user_id, provider, issuer, sub, email, email_verified FROM federated_identities "
                        "WHERE provider = %s AND issuer = %s AND sub = %s;",
                        (provider, issuer, sub),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "id": row[0],
                            "user_id": row[1],
                            "provider": row[2],
                            "issuer": row[3],
                            "sub": row[4],
                            "email": row[5],
                            "email_verified": row[6],
                        }
                    return None
    for fi in _in_memory_db["federated_identities"]:
        if fi["provider"] == provider and fi["issuer"] == issuer and fi["sub"] == sub:
            return fi
    return None


async def db_get_user_linked_providers(user_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT provider, sub, email, created_at FROM federated_identities WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "provider": r[0],
                            "provider_user_id": r[1],
                            "email": r[2],
                            "linked_at": str(r[3]),
                        }
                        for r in rows
                    ]
    return [
        {
            "provider": f["provider"],
            "provider_user_id": f["sub"],
            "email": f.get("email"),
            "linked_at": f.get("created_at", datetime.now(UTC).isoformat()),
        }
        for f in _in_memory_db["federated_identities"]
        if f.get("user_id") == user_id
    ]


# --- Multi-Org & Role Assignments Repository ---
async def db_assign_role(
    user_id: str, role: str, scope_type: str, scope_id: str | None, assigned_by: str
) -> str:
    assignment_id = f"role_{uuid.uuid4().hex[:16]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO role_assignments (id, user_id, role, scope_type, scope_id, assigned_by) VALUES (%s,%s,%s,%s,%s,%s);",
                        (
                            assignment_id,
                            user_id,
                            role,
                            scope_type,
                            scope_id,
                            assigned_by,
                        ),
                    )
                return assignment_id
    _in_memory_db["role_assignments"].append(
        {
            "id": assignment_id,
            "user_id": user_id,
            "role": role,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "assigned_by": assigned_by,
        }
    )
    return assignment_id


async def db_revoke_role(
    user_id: str, role: str, scope_type: str, scope_id: str | None
) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM role_assignments WHERE user_id=%s AND role=%s AND scope_type=%s AND scope_id IS NOT DISTINCT FROM %s;",
                        (user_id, role, scope_type, scope_id),
                    )
                    return cur.rowcount
    before = len(_in_memory_db["role_assignments"])
    _in_memory_db["role_assignments"] = [
        a
        for a in _in_memory_db["role_assignments"]
        if not (
            a.get("user_id") == user_id
            and a.get("role") == role
            and a.get("scope_type") == scope_type
            and a.get("scope_id") == scope_id
        )
    ]
    return before - len(_in_memory_db["role_assignments"])


async def db_get_user_org_memberships(user_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, role, created_at FROM org_memberships WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {"org_id": r[0], "role": r[1], "created_at": str(r[2])}
                        for r in rows
                    ]
    return [m for m in _in_memory_db["org_memberships"] if m.get("user_id") == user_id]


async def db_add_org_membership(
    user_id: str, org_id: str, role: str = "member"
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO org_memberships (user_id, org_id, role) VALUES (%s, %s, %s) "
                        "ON CONFLICT (user_id, org_id) DO UPDATE SET role = EXCLUDED.role;",
                        (user_id, org_id, role),
                    )
                return
    for m in _in_memory_db["org_memberships"]:
        if m.get("user_id") == user_id and m.get("org_id") == org_id:
            m["role"] = role
            return
    _in_memory_db["org_memberships"].append(
        {
            "user_id": user_id,
            "org_id": org_id,
            "role": role,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )


async def db_remove_org_membership(user_id: str, org_id: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM org_memberships WHERE user_id = %s AND org_id = %s;",
                        (user_id, org_id),
                    )
                return
    _in_memory_db["org_memberships"] = [
        m
        for m in _in_memory_db["org_memberships"]
        if not (m.get("user_id") == user_id and m.get("org_id") == org_id)
    ]


# --- Invitations Repository ---
async def db_save_invitation(
    token: str, email: str, org_id: str, role: str, created_by: str, expires_at: str
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO org_invitations (token, email, org_id, role, created_by, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s);",
                        (
                            token,
                            email.lower().strip(),
                            org_id,
                            role,
                            created_by,
                            expires_at,
                        ),
                    )
                return
    _in_memory_db["org_invitations"][token] = {
        "token": token,
        "email": email.lower().strip(),
        "org_id": org_id,
        "role": role,
        "created_by": created_by,
        "expires_at": expires_at,
        "accepted": False,
    }


async def db_get_invitation(token: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT token, email, org_id, role, created_by, expires_at, accepted "
                        "FROM org_invitations WHERE token = %s;",
                        (token,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "token": row[0],
                            "email": row[1],
                            "org_id": row[2],
                            "role": row[3],
                            "created_by": row[4],
                            "expires_at": str(row[5]),
                            "accepted": row[6],
                        }
                    return None
    return _in_memory_db["org_invitations"].get(token)


async def db_accept_invitation(token: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE org_invitations SET accepted = TRUE WHERE token = %s;",
                        (token,),
                    )
                return
    if token in _in_memory_db["org_invitations"]:
        _in_memory_db["org_invitations"][token]["accepted"] = True


# --- SCIM Tokens Repository ---
async def db_save_scim_token(org_id: str, token_hash: str) -> str:
    token_id = f"scim_tok_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_tokens (token_id, org_id, token_hash) VALUES (%s, %s, %s);",
                        (token_id, org_id, token_hash),
                    )
                return token_id
    _in_memory_db["scim_tokens"][token_id] = {
        "token_id": token_id,
        "org_id": org_id,
        "token_hash": token_hash,
    }
    return token_id


async def db_get_scim_token_by_hash(token_hash: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT token_id, org_id, token_hash FROM scim_tokens WHERE token_hash = %s;",
                        (token_hash,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "token_id": row[0],
                            "org_id": row[1],
                            "token_hash": row[2],
                        }
                    return None
    for tok in _in_memory_db["scim_tokens"].values():
        if tok["token_hash"] == token_hash:
            return tok
    return None


# --- IdP Config Repository ---
async def db_get_idp_config(org_id: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, idp_name, sso_type, issuer_url, client_id, enforce_sso, allowed_domains, group_role_mappings, metadata_xml, client_secret "
                        "FROM idp_configs WHERE org_id = %s;",
                        (org_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "org_id": row[0],
                            "idp_name": row[1],
                            "sso_type": row[2],
                            "issuer_url": row[3],
                            "client_id": row[4],
                            "enforce_sso": row[5],
                            "allowed_domains": json.loads(row[6])
                            if isinstance(row[6], str)
                            else row[6],
                            "group_role_mappings": json.loads(row[7])
                            if isinstance(row[7], str)
                            else row[7],
                            "metadata_xml": row[8],
                            "client_secret": row[9],
                        }
                    return None
    return _in_memory_db["idp_configs"].get(org_id)


async def db_save_idp_config(cfg_dict: dict[str, Any]) -> None:
    org_id = cfg_dict["org_id"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO orgs (org_id, org_name, allowed_domains, enforce_sso) "
                        "VALUES (%s, %s, %s::jsonb, %s) ON CONFLICT (org_id) DO NOTHING;",
                        (
                            org_id,
                            f"Org {org_id}",
                            json.dumps(cfg_dict.get("allowed_domains", [])),
                            cfg_dict.get("enforce_sso", False),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO idp_configs (org_id, idp_name, sso_type, issuer_url, client_id, client_secret, enforce_sso, allowed_domains, group_role_mappings, metadata_xml) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) "
                        "ON CONFLICT (org_id) DO UPDATE SET idp_name = EXCLUDED.idp_name, sso_type = EXCLUDED.sso_type, "
                        "issuer_url = EXCLUDED.issuer_url, client_id = EXCLUDED.client_id, client_secret = EXCLUDED.client_secret, "
                        "enforce_sso = EXCLUDED.enforce_sso, allowed_domains = EXCLUDED.allowed_domains, "
                        "group_role_mappings = EXCLUDED.group_role_mappings, metadata_xml = EXCLUDED.metadata_xml, updated_at = NOW();",
                        (
                            org_id,
                            cfg_dict["idp_name"],
                            cfg_dict["sso_type"],
                            cfg_dict["issuer_url"],
                            cfg_dict["client_id"],
                            cfg_dict.get("client_secret"),
                            cfg_dict.get("enforce_sso", False),
                            json.dumps(cfg_dict.get("allowed_domains", [])),
                            json.dumps(cfg_dict.get("group_role_mappings", {})),
                            cfg_dict.get("metadata_xml"),
                        ),
                    )
                return
    _in_memory_db["idp_configs"][org_id] = cfg_dict


async def db_list_all_idp_configs() -> list[dict[str, Any]]:
    configs = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, idp_name, sso_type, issuer_url, client_id, enforce_sso, allowed_domains, group_role_mappings, metadata_xml, client_secret FROM idp_configs;"
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        configs.append(
                            {
                                "org_id": row[0],
                                "idp_name": row[1],
                                "sso_type": row[2],
                                "issuer_url": row[3],
                                "client_id": row[4],
                                "enforce_sso": row[5],
                                "allowed_domains": json.loads(row[6])
                                if isinstance(row[6], str)
                                else row[6],
                                "group_role_mappings": json.loads(row[7])
                                if isinstance(row[7], str)
                                else row[7],
                                "metadata_xml": row[8],
                                "client_secret": row[9],
                            }
                        )
                    return configs
    return list(_in_memory_db["idp_configs"].values())


# --- SCIM Users & Groups Repository ---
async def db_save_scim_user(
    user_data: dict[str, Any], org_id: str | None = None
) -> None:
    scim_id = user_data["id"]
    user_name = user_data["userName"]
    name_obj = user_data.get("name") or {}
    given_name = name_obj.get("givenName") if isinstance(name_obj, dict) else None
    family_name = name_obj.get("familyName") if isinstance(name_obj, dict) else None
    active = user_data.get("active", True)
    raw_payload = json.dumps(user_data)
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_users (scim_id, org_id, user_name, given_name, family_name, active, raw_payload) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) "
                        "ON CONFLICT (scim_id) DO UPDATE SET user_name = EXCLUDED.user_name, given_name = EXCLUDED.given_name, "
                        "family_name = EXCLUDED.family_name, active = EXCLUDED.active, raw_payload = EXCLUDED.raw_payload, updated_at = NOW();",
                        (
                            scim_id,
                            org_id,
                            user_name,
                            given_name,
                            family_name,
                            active,
                            raw_payload,
                        ),
                    )
                return
    _in_memory_db["scim_users"][scim_id] = user_data


async def db_get_scim_user(
    scim_id: str, org_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE scim_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (scim_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE scim_id = %s;",
                            (scim_id,),
                        )
                    row = await cur.fetchone()
                    if row:
                        return json.loads(row[0]) if isinstance(row[0], str) else row[0]
                    return None
    return _in_memory_db["scim_users"].get(scim_id)


async def db_delete_scim_user(scim_id: str, org_id: str | None = None) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "DELETE FROM scim_users WHERE scim_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (scim_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM scim_users WHERE scim_id = %s;", (scim_id,)
                        )
                return True
    if scim_id in _in_memory_db["scim_users"]:
        del _in_memory_db["scim_users"][scim_id]
        return True
    return False


async def db_list_scim_users(org_id: str | None = None) -> list[dict[str, Any]]:
    users = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE org_id = %s OR org_id IS NULL;",
                            (org_id,),
                        )
                    else:
                        await cur.execute("SELECT raw_payload FROM scim_users;")
                    rows = await cur.fetchall()
                    for row in rows:
                        users.append(
                            json.loads(row[0]) if isinstance(row[0], str) else row[0]
                        )
                    return users
    return list(_in_memory_db["scim_users"].values())


async def db_save_scim_group(
    group_data: dict[str, Any], org_id: str | None = None
) -> None:
    grp_id = group_data["id"]
    display_name = group_data.get("displayName", "")
    members = json.dumps(group_data.get("members", []))
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_groups (group_id, org_id, display_name, members) VALUES (%s, %s, %s, %s::jsonb) "
                        "ON CONFLICT (group_id) DO UPDATE SET display_name = EXCLUDED.display_name, members = EXCLUDED.members;",
                        (grp_id, org_id, display_name, members),
                    )
                return
    _in_memory_db["scim_groups"][grp_id] = group_data


async def db_get_scim_group(
    group_id: str, org_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE group_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (group_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE group_id = %s;",
                            (group_id,),
                        )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "id": row[0],
                            "displayName": row[1],
                            "members": json.loads(row[2])
                            if isinstance(row[2], str)
                            else row[2],
                        }
                    return None
    return _in_memory_db["scim_groups"].get(group_id)


async def db_delete_scim_group(group_id: str, org_id: str | None = None) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "DELETE FROM scim_groups WHERE group_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (group_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM scim_groups WHERE group_id = %s;", (group_id,)
                        )
                return True
    if group_id in _in_memory_db["scim_groups"]:
        del _in_memory_db["scim_groups"][group_id]
        return True
    return False


async def db_list_scim_groups(org_id: str | None = None) -> list[dict[str, Any]]:
    groups = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE org_id = %s OR org_id IS NULL;",
                            (org_id,),
                        )
                    else:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups;"
                        )
                    rows = await cur.fetchall()
                    for row in rows:
                        groups.append(
                            {
                                "id": row[0],
                                "displayName": row[1],
                                "members": json.loads(row[2])
                                if isinstance(row[2], str)
                                else row[2],
                            }
                        )
                    return groups
    return list(_in_memory_db["scim_groups"].values())


# --- Delegated Permissions & Trip Sharing Repository ---
async def db_save_delegated_permission(delegation_dict: dict[str, Any]) -> str:
    del_id = delegation_dict.get("id") or f"del_{uuid.uuid4().hex[:12]}"
    delegation_dict["id"] = del_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO delegated_permissions (id, grantor_user_id, delegate_user_id, resource_type, resource_id, permissions, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s);",
                        (
                            del_id,
                            delegation_dict["grantor_user_id"],
                            delegation_dict["delegate_user_id"],
                            delegation_dict["resource_type"],
                            delegation_dict["resource_id"],
                            json.dumps(delegation_dict["permissions"]),
                            delegation_dict["expires_at"],
                        ),
                    )
                return del_id
    _in_memory_db["delegated_permissions"][del_id] = delegation_dict
    return del_id


async def db_save_trip_share(share_dict: dict[str, Any]) -> str:
    share_id = share_dict.get("id") or f"share_{uuid.uuid4().hex[:12]}"
    share_dict["id"] = share_id
    raw_trip_id = share_dict["trip_id"]
    normalized_trip_id = (
        raw_trip_id if raw_trip_id.startswith("trip_") else f"trip_{raw_trip_id}"
    )
    tenant_id = share_dict.get("tenant_id")
    if not tenant_id:
        raise ValueError("tenant_id is required when saving a trip share")
    share_dict["trip_id"] = normalized_trip_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trip_shares (id, trip_id, tenant_id, owner_id, grantee_id, permission_level, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (trip_id, grantee_id) DO UPDATE SET permission_level = EXCLUDED.permission_level, expires_at = EXCLUDED.expires_at;",
                        (
                            share_id,
                            normalized_trip_id,
                            tenant_id,
                            share_dict["owner_id"],
                            share_dict["grantee_id"],
                            share_dict.get("permission_level", "read"),
                            share_dict.get("expires_at"),
                        ),
                    )
                return share_id
    _in_memory_db["trip_shares"][share_id] = share_dict
    return share_id


# --- Trips & Usage Repository ---
async def upsert_trip_result(
    tenant_id: str,
    user_id: str,
    correlation_id: str,
    user_query: str,
    flight_results: str = "",
    hotel_results: str = "",
    weather_results: str = "",
    destination_results: str = "",
    activities_results: str = "",
    transport_results: str = "",
    requirements_results: str = "",
    itinerary: str = "",
    final_response: str = "",
    flight_degraded: bool = False,
    hotel_degraded: bool = False,
    weather_degraded: bool = False,
    destination_degraded: bool = False,
    activities_degraded: bool = False,
    transport_degraded: bool = False,
    requirements_degraded: bool = False,
    status: str | None = None,
    mode: str = "full",
    target_day: int | None = None,
    target_section: str | None = None,
    preserve_user_edits: bool = True,
    expected_version_number: int | None = None,
    gen_items: list[dict[str, Any]] | None = None,
    gen_budgets: list[dict[str, Any]] | None = None,
    provider_results_metadata: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Fenced Trip Store completion and persistence handler (Gaps B, C, D).
    Checks active correlation ID, verifies non-CANCELLED status, normalizes synthesis output,
    preserves user-edited itinerary items, maps status to COMPLETED or PARTIAL (never 'DONE'),
    creates immutable trip_versions snapshot, and appends completion outbox record.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, user_id, status, active_correlation_id, lock_version FROM trips WHERE (correlation_id = %s OR trip_id = %s OR active_correlation_id = %s) AND tenant_id = %s FOR UPDATE;",
                        (correlation_id, correlation_id, correlation_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        logger.warning(
                            f"Trip not found for correlation '{correlation_id}'; ignoring synthesis completion."
                        )
                        return None
                    (
                        real_trip_id,
                        _owner_id,
                        current_status,
                        active_cid,
                        current_lock,
                    ) = t_row[0], t_row[1], t_row[2], t_row[3], t_row[4]
                    if current_status in ("CANCELLED", "ARCHIVED"):
                        logger.warning(
                            f"Trip '{real_trip_id}' is in terminal status '{current_status}'; ignoring synthesis completion."
                        )
                        return None
                    if active_cid != correlation_id or current_status != "PLANNING":
                        logger.warning(
                            "Rejecting synthesis completion for trip %s: active correlation/status fence failed (active=%s, status=%s).",
                            real_trip_id,
                            active_cid,
                            current_status,
                        )
                        return None
                    if expected_version_number is None or int(
                        expected_version_number
                    ) != int(current_lock):
                        logger.warning(
                            "Rejecting stale synthesis completion for trip %s: expected lock version %s, current lock version %s.",
                            real_trip_id,
                            expected_version_number,
                            current_lock,
                        )
                        return None
                    # Compute Phase 4 status mapping
                    final_status = (
                        "PARTIAL"
                        if (
                            flight_degraded
                            or hotel_degraded
                            or weather_degraded
                            or destination_degraded
                            or activities_degraded
                            or transport_degraded
                            or requirements_degraded
                        )
                        else "COMPLETED"
                    )
                    # Update trips record
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, flight_results, hotel_results, weather_results,
                            itinerary, final_response, flight_degraded, hotel_degraded,
                            weather_degraded, status, last_planned_at, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), 1, NOW(), NOW())
                        ON CONFLICT (trip_id, tenant_id) DO UPDATE SET
                            flight_results = EXCLUDED.flight_results,
                            hotel_results = EXCLUDED.hotel_results,
                            weather_results = EXCLUDED.weather_results,
                            itinerary = EXCLUDED.itinerary,
                            final_response = EXCLUDED.final_response,
                            flight_degraded = EXCLUDED.flight_degraded,
                            hotel_degraded = EXCLUDED.hotel_degraded,
                            weather_degraded = EXCLUDED.weather_degraded,
                            status = EXCLUDED.status,
                            planning_completed_at = NOW(),
                            active_correlation_id = NULL,
                            updated_at = NOW(),
                            lock_version = trips.lock_version + 1
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version;
                        """,
                        (
                            real_trip_id,
                            tenant_id,
                            user_id,
                            correlation_id,
                            correlation_id,
                            user_query,
                            flight_results,
                            hotel_results,
                            weather_results,
                            itinerary,
                            final_response,
                            flight_degraded,
                            hotel_degraded,
                            weather_degraded,
                            final_status,
                        ),
                    )
                    res_row = await cur.fetchone()
                    # Normalize structured items and budgets if not supplied
                    if not gen_items or not gen_budgets:
                        from services.synthesis_service.synthesizer import (
                            normalize_synthesis_output,
                        )

                        norm_items, norm_budgets = normalize_synthesis_output(
                            itinerary,
                            final_response,
                            flight_results,
                            hotel_results,
                            weather_results,
                        )
                        if not gen_items:
                            gen_items = norm_items
                        if not gen_budgets:
                            gen_budgets = norm_budgets
                    # Section 4.4 Merge Rules: Scope deletion and user-edit/lock protection
                    sec_cat_map = {
                        "flight": ["flight"],
                        "flights": ["flight"],
                        "hotel": ["hotel"],
                        "lodging": ["hotel"],
                        "accommodations": ["hotel"],
                        "activities": ["activity"],
                        "activity": ["activity"],
                        "weather": ["activity"],
                        "meals": ["meal"],
                        "meal": ["meal"],
                        "food": ["meal"],
                        "transit": ["transit"],
                        "transport": ["transit"],
                    }
                    if mode == "day" and target_day is not None:
                        await cur.execute(
                            "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                            (real_trip_id, tenant_id, target_day),
                        )
                    elif mode == "section" and target_section:
                        cats = sec_cat_map.get(target_section.lower(), [target_section])
                        await cur.execute(
                            "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND category = ANY(%s) AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                            (real_trip_id, tenant_id, cats),
                        )
                    elif mode == "full":
                        if preserve_user_edits:
                            await cur.execute(
                                "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                                (real_trip_id, tenant_id),
                            )
                        else:
                            await cur.execute(
                                "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND NOT (COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                                (real_trip_id, tenant_id),
                            )
                    # Filter and insert generated items
                    for item in gen_items:
                        item_day = item.get("day_number", 1)
                        item_cat = item.get("category", "activity")
                        if mode == "day" and target_day is not None:
                            item_day = target_day
                        if mode == "section" and target_section:
                            cats = sec_cat_map.get(
                                target_section.lower(), [target_section]
                            )
                            if item_cat not in cats:
                                continue
                        item_id = f"item_{uuid.uuid4().hex[:12]}"
                        meta = {
                            "edit": {
                                "is_user_edited": False,
                                "locked_from_regeneration": False,
                            },
                            "generation": {
                                "workflow_correlation_id": correlation_id,
                                "mode": mode,
                                "target_day": target_day,
                                "target_section": target_section,
                                "generated_at": datetime.now(UTC).isoformat(),
                            },
                        }
                        await cur.execute(
                            """
                            INSERT INTO itinerary_items (
                                item_id, trip_id, tenant_id, day_number, sort_order, title,
                                description, category, start_time, end_time, location_name,
                                latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW(), NOW());
                            """,
                            (
                                item_id,
                                real_trip_id,
                                tenant_id,
                                item_day,
                                item.get("sort_order", 1),
                                item.get("title", "Generated Activity")[:255],
                                item.get("description", ""),
                                item_cat,
                                item.get("start_time"),
                                item.get("end_time"),
                                item.get("location_name"),
                                item.get("latitude"),
                                item.get("longitude"),
                                float(item.get("estimated_cost", 0.0)),
                                item.get("currency", "USD"),
                                item.get("booking_reference"),
                                json.dumps(meta),
                            ),
                        )
                    # Rebalance every affected day after generated rows are merged with preserved manual rows.
                    await cur.execute(
                        "SELECT DISTINCT day_number FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s ORDER BY day_number;",
                        (real_trip_id, tenant_id),
                    )
                    for (affected_day,) in await cur.fetchall():
                        await cur.execute(
                            "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                            (real_trip_id, tenant_id, affected_day),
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
                            (real_trip_id, tenant_id, affected_day),
                        )
                    # Rule 9: Budget protection - update or insert budget entries
                    await cur.execute(
                        "SELECT entry_id, category, allocated_amount, actual_amount, notes FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    existing_budgets = {
                        b[1]: {
                            "entry_id": b[0],
                            "allocated": float(b[2] or 0.0),
                            "actual": float(b[3] or 0.0),
                            "notes": b[4] or "",
                        }
                        for b in await cur.fetchall()
                    }
                    for b_item in gen_budgets:
                        cat = b_item.get("category", "misc")
                        if mode == "day":
                            continue
                        if mode == "section":
                            sec_key = (target_section or "").lower()
                            budget_scope = {
                                "flight": {"flight", "flights"},
                                "flights": {"flight", "flights"},
                                "hotel": {"hotel", "lodging"},
                                "lodging": {"hotel", "lodging"},
                                "accommodations": {"hotel", "lodging"},
                                "activity": {"activity", "activities"},
                                "activities": {"activity", "activities"},
                                "meal": {"meal", "food"},
                                "meals": {"meal", "food"},
                                "food": {"meal", "food"},
                                "transit": {"transit", "transport"},
                                "transport": {"transit", "transport"},
                            }.get(sec_key, {sec_key})
                            if str(cat).lower() not in budget_scope:
                                continue
                        alloc = float(b_item.get("allocated_amount", 0.0))
                        if cat in existing_budgets:
                            eb = existing_budgets[cat]
                            # Protect actual amounts and manual allocations
                            if eb["actual"] > 0.0 or "manual" in eb["notes"].lower():
                                continue
                            if alloc > 0.0 or mode == "full":
                                await cur.execute(
                                    "UPDATE budget_entries SET allocated_amount = %s, updated_at = NOW() WHERE entry_id = %s AND tenant_id = %s;",
                                    (alloc, tenant_id, eb["entry_id"]),
                                )
                        else:
                            entry_id = f"bud_{uuid.uuid4().hex[:12]}"
                            await cur.execute(
                                """
                                INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                                VALUES (%s, %s, %s, %s, %s, 0.0, %s, %s, NOW(), NOW());
                                """,
                                (
                                    entry_id,
                                    real_trip_id,
                                    tenant_id,
                                    cat,
                                    alloc,
                                    b_item.get("currency", "USD"),
                                    b_item.get(
                                        "notes", f"Initial allocation for {cat}"
                                    ),
                                ),
                            )
                    # Persist only provider metadata carried through the synthesis barrier.
                    # Never invent provider identities, latency, or live status from domain names.
                    provider_results_metadata = provider_results_metadata or {}
                    for dom, metadata in provider_results_metadata.items():
                        if not isinstance(metadata, dict):
                            continue
                        provider_id = metadata.get("provider_id") or "unknown"
                        provider_name = (
                            metadata.get("provider_name")
                            or metadata.get("source")
                            or provider_id
                        )
                        fetch_status = (
                            metadata.get("status")
                            or metadata.get("fetch_status")
                            or "unknown"
                        )
                        event_id = metadata.get("event_id")
                        attempt_id = metadata.get("attempt_id")
                        stable_key = (
                            metadata.get("idempotency_key")
                            or f"{event_id or correlation_id}:{dom}"
                        )
                        prov_id = f"prov_{uuid.uuid4().hex[:12]}"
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
                                prov_id,
                                real_trip_id,
                                tenant_id,
                                provider_name,
                                dom,
                                fetch_status,
                                metadata.get("latency_ms"),
                                metadata.get("raw_payload_hash")
                                or metadata.get("payload_hash"),
                                metadata.get("fetched_at"),
                                correlation_id,
                                attempt_id,
                                event_id,
                                provider_id,
                                metadata.get("expires_at"),
                                metadata.get("source_url"),
                                metadata.get("freshness_seconds"),
                                json.dumps(metadata),
                                stable_key,
                            ),
                        )
                        usage_id = f"pusg_{uuid.uuid4().hex[:14]}"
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
                                real_trip_id,
                                correlation_id,
                                attempt_id,
                                event_id,
                                provider_id,
                                provider_name,
                                dom,
                                metadata.get("operation", "search"),
                                fetch_status,
                                metadata.get("latency_ms"),
                                int(metadata.get("retry_count", 0)),
                                metadata.get("pricing_model", "unknown"),
                                metadata.get("estimated_cost"),
                                metadata.get("actual_cost"),
                                metadata.get("currency"),
                                metadata.get("quality_score"),
                                metadata.get("fetched_at"),
                                metadata.get("expires_at"),
                                stable_key,
                            ),
                        )
                        await cur.execute(
                            "SELECT usage_id FROM provider_usage WHERE tenant_id = %s AND idempotency_key = %s;",
                            (tenant_id, stable_key),
                        )
                        persisted_usage = await cur.fetchone()
                        if persisted_usage:
                            usage_id = persisted_usage[0]
                        quality_score = metadata.get("quality_score")
                        if quality_score is not None:
                            components = (
                                metadata.get("quality_components")
                                or metadata.get("component_scores")
                                or {}
                            )
                            reason_codes = metadata.get("quality_reason_codes") or []
                            await cur.execute(
                                """INSERT INTO provider_quality_observations (
                                    observation_id, tenant_id, trip_id, usage_id, provider_id, domain,
                                    operation, total_score, component_scores, reason_codes, evidence_refs,
                                    schema_version, observed_at, idempotency_key
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                                          %s::jsonb, %s, COALESCE(%s::timestamptz, NOW()), %s)
                                ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;""",
                                (
                                    f"pq_{uuid.uuid4().hex[:14]}",
                                    tenant_id,
                                    real_trip_id,
                                    usage_id,
                                    provider_id,
                                    dom,
                                    metadata.get("operation", "search"),
                                    max(0.0, min(1.0, float(quality_score))),
                                    json.dumps(components),
                                    json.dumps(reason_codes),
                                    json.dumps(metadata.get("evidence_refs") or []),
                                    metadata.get("schema_version", "1.0"),
                                    metadata.get("fetched_at"),
                                    f"{stable_key}:quality",
                                ),
                            )
                    # Create Version Snapshot
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"AI synthesis completed ({final_status})",
                        conn=conn,
                        source_kind="ai_generation",
                    )
                    # Update workflow attempts
                    await cur.execute(
                        "UPDATE trip_workflow_attempts SET status = %s, completed_at = NOW(), updated_at = NOW() WHERE correlation_id = %s AND trip_id = %s AND tenant_id = %s AND status IN ('QUEUED', 'RUNNING');",
                        (final_status, correlation_id, real_trip_id, tenant_id),
                    )
                    # Record trip_event & outbox completion event
                    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": correlation_id,
                        "status": final_status,
                        "flight_degraded": flight_degraded,
                        "hotel_degraded": hotel_degraded,
                        "weather_degraded": weather_degraded,
                        "workflow_mode": mode,
                        "target_day": target_day,
                        "target_section": target_section,
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/trip-store",
                        "type": "com.travelbrain.trip.synthesis.completed.v1",
                        "subject": correlation_id,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            correlation_id,
                            "com.travelbrain.synthesis.completed.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            correlation_id,
                            "stream:travel:synthesis:completed",
                            "com.travelbrain.trip.synthesis.completed.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    return {
                        "trip_id": res_row[0],
                        "tenant_id": res_row[1],
                        "user_id": res_row[2],
                        "correlation_id": res_row[3],
                        "status": res_row[4],
                        "lock_version": res_row[5],
                    }
    # In-memory fallback
    t_entry = None
    for t in _in_memory_db["trips"].values():
        if t.get("tenant_id") == tenant_id and (
            t.get("active_correlation_id") == correlation_id
            or t.get("correlation_id") == correlation_id
            or t.get("trip_id") == correlation_id
        ):
            t_entry = t
            break
    if not t_entry:
        return None
    final_status = (
        "PARTIAL"
        if (
            flight_degraded
            or hotel_degraded
            or weather_degraded
            or destination_degraded
            or activities_degraded
            or transport_degraded
            or requirements_degraded
        )
        else "COMPLETED"
    )
    t_entry["status"] = final_status
    t_entry["flight_results"] = flight_results
    t_entry["hotel_results"] = hotel_results
    t_entry["weather_results"] = weather_results
    t_entry["destination_results"] = destination_results
    t_entry["activities_results"] = activities_results
    t_entry["transport_results"] = transport_results
    t_entry["requirements_results"] = requirements_results
    for domain_name, metadata in (provider_results_metadata or {}).items():
        if not isinstance(metadata, dict):
            continue
        stable_key = (
            metadata.get("idempotency_key")
            or f"{metadata.get('event_id') or correlation_id}:{domain_name}"
        )
        if not any(
            row.get("tenant_id") == tenant_id
            and row.get("idempotency_key") == stable_key
            for row in _in_memory_db["provider_provenance"]
        ):
            _in_memory_db["provider_provenance"].append(
                {
                    "provenance_id": f"prov_{uuid.uuid4().hex[:12]}",
                    "trip_id": t_entry["trip_id"],
                    "tenant_id": tenant_id,
                    "provider_name": metadata.get("provider_name")
                    or metadata.get("source")
                    or metadata.get("provider_id")
                    or "unknown",
                    "provider_id": metadata.get("provider_id"),
                    "domain": domain_name,
                    "fetch_status": metadata.get("status", "unknown"),
                    "latency_ms": metadata.get("latency_ms"),
                    "raw_payload_hash": metadata.get("raw_payload_hash")
                    or metadata.get("payload_hash"),
                    "fetched_at": metadata.get("fetched_at"),
                    "expires_at": metadata.get("expires_at"),
                    "metadata": metadata,
                    "idempotency_key": stable_key,
                }
            )
        if not any(
            row.get("tenant_id") == tenant_id
            and row.get("idempotency_key") == stable_key
            for row in _in_memory_db["provider_usage"]
        ):
            _in_memory_db["provider_usage"].append(
                {
                    "usage_id": f"pusg_{uuid.uuid4().hex[:14]}",
                    "tenant_id": tenant_id,
                    "trip_id": t_entry["trip_id"],
                    "correlation_id": correlation_id,
                    "attempt_id": metadata.get("attempt_id"),
                    "event_id": metadata.get("event_id"),
                    "provider_id": metadata.get("provider_id") or "unknown",
                    "provider_name": metadata.get("provider_name")
                    or metadata.get("source"),
                    "domain": domain_name,
                    "operation": metadata.get("operation", "search"),
                    "outcome": metadata.get("status", "unknown"),
                    "latency_ms": metadata.get("latency_ms"),
                    "estimated_cost": metadata.get("estimated_cost"),
                    "actual_cost": metadata.get("actual_cost"),
                    "currency": metadata.get("currency"),
                    "quality_score": metadata.get("quality_score"),
                    "idempotency_key": stable_key,
                }
            )
    t_entry["itinerary"] = itinerary
    t_entry["final_response"] = final_response
    t_entry["active_correlation_id"] = None
    t_entry["lock_version"] = t_entry.get("lock_version", 1) + 1
    return {
        "trip_id": t_entry["trip_id"],
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": correlation_id,
        "status": final_status,
        "lock_version": t_entry["lock_version"],
    }


async def db_can_access_trip(
    user_id: str, trip_id: str, tenant_id: str, action: str = "read"
) -> bool:
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        return False
    if trip.get("tenant_id") != tenant_id:
        return False
    if trip.get("user_id") == user_id:
        return True
    canonical_trip_id = trip.get("trip_id") or (
        trip_id if trip_id.startswith("trip_") else f"trip_{trip_id}"
    )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT permission_level FROM trip_shares WHERE trip_id=%s AND grantee_id=%s AND (expires_at IS NULL OR expires_at > NOW());",
                        (canonical_trip_id, user_id),
                    )
                    share = await cur.fetchone()
                    allowed_levels = {
                        "read": {"read", "write", "admin"},
                        "write": {"write", "admin"},
                        "edit": {"write", "admin"},
                        "plan": {"write", "admin"},
                        "cancel": {"admin"},
                        "delete": {"admin"},
                        "share": {"admin"},
                        "archive": {"admin"},
                        "restore": {"admin"},
                    }
                    if share and share[0] in allowed_levels.get(action, set()):
                        return True
                    await cur.execute(
                        "SELECT role FROM trip_collaborators WHERE trip_id=%s AND user_id=%s;",
                        (canonical_trip_id, user_id),
                    )
                    collab = await cur.fetchone()
                    if collab:
                        c_role = collab[0]
                        collab_allowed = {
                            "read": {"viewer", "editor", "co_owner", "admin", "owner"},
                            "write": {"editor", "co_owner", "admin", "owner"},
                            "edit": {"editor", "co_owner", "admin", "owner"},
                            "plan": {"editor", "co_owner", "admin", "owner"},
                            "cancel": {"co_owner", "admin", "owner"},
                            "share": {"co_owner", "admin", "owner"},
                            "delete": {"co_owner", "owner", "admin"},
                            "archive": {"co_owner", "admin", "owner"},
                            "restore": {"co_owner", "admin", "owner"},
                        }
                        if c_role in collab_allowed.get(action, set()):
                            return True
                    await cur.execute(
                        "SELECT permissions FROM delegated_permissions WHERE delegate_user_id=%s AND resource_type='trip' AND resource_id IN (%s, %s) AND expires_at > NOW();",
                        (user_id, canonical_trip_id, trip_id),
                    )
                    for row in await cur.fetchall():
                        permissions = (
                            row[0] if isinstance(row[0], list) else json.loads(row[0])
                        )
                        if (
                            action in permissions
                            or (action == "read" and "write" in permissions)
                            or "manage" in permissions
                        ):
                            return True
                return False
    for share in _in_memory_db["trip_shares"].values():
        if share.get("trip_id") == trip_id and share.get("grantee_id") == user_id:
            expiry = share.get("expires_at")
            if not expiry or str(expiry) > datetime.now(UTC).isoformat():
                level = share.get("permission_level", "read")
                if level in {"admin", "write", "read"} and action == "read":
                    return True
                if level in {"admin", "write"} and action == "write":
                    return True
                if level == "admin" and action in ("share", "delete"):
                    return True
    for delegation in _in_memory_db["delegated_permissions"].values():
        if (
            delegation.get("resource_type") == "trip"
            and delegation.get("resource_id") == trip_id
            and delegation.get("delegate_user_id") == user_id
        ):
            expiry = delegation.get("expires_at")
            try:
                expires_at = datetime.fromisoformat(str(expiry)) if expiry else None
            except ValueError:
                expires_at = None
            if expires_at and expires_at > datetime.now(UTC):
                permissions = delegation.get("permissions", [])
                if (
                    action in permissions
                    or (action == "read" and "write" in permissions)
                    or "manage" in permissions
                ):
                    return True
    return False


async def get_trip_by_id(
    correlation_id: str,
    tenant_id: str,
    replica: bool = False,
    include_deleted: bool = False,
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                               user_query, title, destination, departure_city, start_date, end_date,
                               currency, flight_results, hotel_results, weather_results, itinerary,
                               final_response, flight_degraded, hotel_degraded, weather_degraded, status,
                               planning_attempt_count, planning_started_at, planning_completed_at,
                               last_failed_at, cancelled_at, archived_at, archived_from_status, deleted_at,
                               last_error_code, last_error_message, lock_version, updated_by, created_at, updated_at
                        FROM trips
                        WHERE (
                            correlation_id = %s OR trip_id = %s OR active_correlation_id = %s
                            OR EXISTS (
                                SELECT 1 FROM trip_workflow_attempts a
                                WHERE a.trip_id = trips.trip_id
                                  AND a.tenant_id = trips.tenant_id
                                  AND a.correlation_id = %s
                            )
                        )
                          AND tenant_id = %s
                          AND (deleted_at IS NULL OR %s = TRUE);
                        """,
                        (
                            correlation_id,
                            correlation_id,
                            correlation_id,
                            correlation_id,
                            tenant_id,
                            include_deleted,
                        ),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "trip_id": row[0],
                            "tenant_id": row[1],
                            "user_id": row[2],
                            "correlation_id": row[3],
                            "active_correlation_id": row[4],
                            "user_query": row[5] or "",
                            "title": row[6] or f"Trip {row[0][-6:]}",
                            "destination": row[7],
                            "departure_city": row[8],
                            "start_date": str(row[9]) if row[9] else None,
                            "end_date": str(row[10]) if row[10] else None,
                            "currency": row[11] or "USD",
                            "flight_results": row[12] or "",
                            "hotel_results": row[13] or "",
                            "weather_results": row[14] or "",
                            "itinerary": row[15] or "",
                            "final_response": row[16] or "",
                            "flight_degraded": bool(row[17]),
                            "hotel_degraded": bool(row[18]),
                            "weather_degraded": bool(row[19]),
                            "status": row[20],
                            "planning_attempt_count": row[21] or 0,
                            "planning_started_at": str(row[22]) if row[22] else None,
                            "planning_completed_at": str(row[23]) if row[23] else None,
                            "last_failed_at": str(row[24]) if row[24] else None,
                            "cancelled_at": str(row[25]) if row[25] else None,
                            "archived_at": str(row[26]) if row[26] else None,
                            "archived_from_status": row[27],
                            "deleted_at": str(row[28]) if row[28] else None,
                            "last_error_code": row[29],
                            "last_error_message": row[30],
                            "lock_version": row[31] or 1,
                            "updated_by": row[32],
                            "created_at": str(row[33]),
                            "updated_at": str(row[34]) if row[34] else str(row[33]),
                        }
                    return None
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (
                t.get("trip_id") == correlation_id
                or t.get("correlation_id") == correlation_id
                or t.get("active_correlation_id") == correlation_id
            )
            and t.get("tenant_id") == tenant_id
            and (include_deleted or t.get("deleted_at") is None)
        ):
            return t
    return None


async def db_list_user_trips(
    user_id: str,
    tenant_id: str,
    limit: int | None = None,
    cursor: str | None = None,
    status: str | None = None,
    replica: bool = True,
) -> dict[str, Any] | list[dict[str, Any]]:
    trips: list[dict[str, Any]] = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    query = (
                        "SELECT trip_id, tenant_id, user_id, correlation_id, user_query, status, created_at "
                        "FROM trips WHERE ("
                        "user_id = %s "
                        "OR trip_id IN (SELECT trip_id FROM trip_shares WHERE grantee_id = %s AND (expires_at IS NULL OR expires_at > NOW())) "
                        "OR trip_id IN (SELECT trip_id FROM trip_collaborators WHERE user_id = %s)"
                        ") AND tenant_id = %s AND deleted_at IS NULL"
                    )
                    params: list[Any] = [user_id, user_id, user_id, tenant_id]
                    if status:
                        query += " AND status = %s"
                        params.append(status.upper())
                    if cursor:
                        query += " AND created_at < %s"
                        params.append(cursor)
                    query += " ORDER BY created_at DESC"
                    if limit:
                        query += " LIMIT %s"
                        params.append(limit)
                    await cur.execute(query, tuple(params))
                    rows = await cur.fetchall()
                    for r in rows:
                        trips.append(
                            {
                                "trip_id": r[0],
                                "tenant_id": r[1],
                                "user_id": r[2],
                                "correlation_id": r[3],
                                "user_query": r[4],
                                "status": r[5],
                                "created_at": str(r[6]),
                            }
                        )
                    next_cursor = (
                        str(trips[-1]["created_at"])
                        if (limit and len(trips) == limit and trips)
                        else None
                    )
                    if limit is not None or cursor is not None or status is not None:
                        return {
                            "trips": trips,
                            "items": trips,
                            "next_cursor": next_cursor,
                        }
                    return {"trips": trips}
    for t in _in_memory_db["trips"].values():
        if (
            (
                t.get("user_id") == user_id
                or db_can_access_trip_sync_memory(user_id, t.get("trip_id"))
            )
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            if status and t.get("status") != status.upper():
                continue
            trips.append(t)
    if limit is not None or cursor is not None or status is not None:
        return {"trips": trips, "items": trips, "next_cursor": None}
    return {"trips": trips}


def db_can_access_trip_sync_memory(user_id: str, trip_id: str) -> bool:
    for s in _in_memory_db["trip_shares"].values():
        if s.get("trip_id") == trip_id and s.get("grantee_id") == user_id:
            return True
    return False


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


def calculate_cost(
    provider_name: str, model_name: str, prompt_tokens: int, completion_tokens: int
) -> float:
    p_lower = provider_name.lower()
    if "groq" in p_lower:
        return (prompt_tokens * 0.59 / 1_000_000.0) + (
            completion_tokens * 0.79 / 1_000_000.0
        )
    elif "gemini" in p_lower:
        return (prompt_tokens * 0.15 / 1_000_000.0) + (
            completion_tokens * 0.60 / 1_000_000.0
        )
    return 0.0


async def record_llm_usage(
    tenant_id: str,
    user_id: str,
    correlation_id: str,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    latency_ms: float,
    cost_estimate: float | None = None,
    *,
    trip_id: str | None = None,
    attempt_id: str | None = None,
    event_id: str | None = None,
    agent_name: str | None = None,
    task_name: str | None = None,
    prompt_version: str | None = None,
    idempotency_key: str | None = None,
) -> str:
    usage_id = f"usg_{uuid.uuid4().hex[:12]}"
    idempotency_key = (
        idempotency_key
        or f"{correlation_id}:{agent_name or 'llm'}:{task_name or model}"
    )
    cost = (
        cost_estimate
        if cost_estimate is not None
        else calculate_cost(provider, model, prompt_tokens, completion_tokens)
    )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO llm_usage (id, tenant_id, user_id, correlation_id, provider, model, prompt_tokens, completion_tokens, total_tokens, latency_ms, cost_estimate, trip_id, attempt_id, event_id, agent_name, task_name, prompt_version, idempotency_key) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING;",
                        (
                            usage_id,
                            tenant_id,
                            user_id,
                            correlation_id,
                            provider,
                            model,
                            prompt_tokens,
                            completion_tokens,
                            total_tokens,
                            latency_ms,
                            cost,
                            trip_id,
                            attempt_id,
                            event_id,
                            agent_name,
                            task_name,
                            prompt_version,
                            idempotency_key,
                        ),
                    )
                return usage_id
    for existing_usage in _in_memory_db["llm_usage"]:
        if (
            existing_usage.get("tenant_id") == tenant_id
            and existing_usage.get("idempotency_key") == idempotency_key
        ):
            return existing_usage["id"]
    _in_memory_db["llm_usage"].append(
        {
            "id": usage_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "correlation_id": correlation_id,
            "provider": provider,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "latency_ms": latency_ms,
            "cost_estimate": cost,
            "trip_id": trip_id,
            "attempt_id": attempt_id,
            "event_id": event_id,
            "agent_name": agent_name,
            "task_name": task_name,
            "prompt_version": prompt_version,
            "idempotency_key": idempotency_key,
        }
    )
    return usage_id


# --- Outbox Relay Functions ---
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
                            ce = CloudEvent[Any](
                                id=f"outbox:{outbox_id}",
                                source="/services/outbox-relay",
                                type=event_type,
                                subject=cid,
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
                key in payload
                for key in ("specversion", "id", "source", "type", "data")
            ):
                ce = CloudEvent[Any](**payload)
            else:
                stable_id = (
                    item.get("id")
                    or f"outbox:{item['tenant_id']}:{item['correlation_id']}:{item['event_type']}"
                )
                ce = CloudEvent[Any](
                    id=stable_id,
                    source="/services/outbox-relay",
                    type=item["event_type"],
                    subject=item["correlation_id"],
                    data=payload,
                )
            await event_bus.publish(item["stream_name"], ce)
            item["processed"] = True
            relayed_count += 1
    return relayed_count


async def db_record_login_history(entry_dict: dict[str, Any]) -> str:
    log_id = entry_dict.get("id") or f"log_{uuid.uuid4().hex[:12]}"
    entry_dict["id"] = log_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO login_history (id, user_id, provider, ip_address, user_agent, status, suspicious, details) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s);",
                        (
                            log_id,
                            entry_dict["user_id"],
                            entry_dict["provider"],
                            entry_dict["ip_address"],
                            entry_dict["user_agent"],
                            entry_dict["status"],
                            entry_dict.get("suspicious", False),
                            entry_dict.get("details"),
                        ),
                    )
                return log_id
    _in_memory_db["login_history"].append(entry_dict)
    return log_id


async def db_get_login_history(user_id: str, limit: int = 20) -> list[dict[str, Any]]:
    logs = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, user_id, provider, ip_address, user_agent, status, suspicious, details, timestamp "
                        "FROM login_history WHERE user_id = %s ORDER BY timestamp DESC LIMIT %s;",
                        (user_id, limit),
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        logs.append(
                            {
                                "id": row[0],
                                "user_id": row[1],
                                "provider": row[2],
                                "ip_address": row[3],
                                "user_agent": row[4],
                                "status": row[5],
                                "suspicious": row[6],
                                "details": row[7],
                                "timestamp": str(row[8]),
                            }
                        )
                    return logs
    return [
        l
        for l in _in_memory_db["login_history"]
        if l and isinstance(l, dict) and l.get("user_id") == user_id
    ][:limit]


async def db_save_active_session(session_dict: dict[str, Any]) -> str:
    sid = session_dict["session_id"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO active_sessions (session_id, user_id, ip_address, user_agent, device_fingerprint, is_trusted, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (session_id) DO UPDATE SET last_active_at = NOW();",
                        (
                            sid,
                            session_dict["user_id"],
                            session_dict["ip_address"],
                            session_dict["user_agent"],
                            session_dict.get("device_fingerprint"),
                            session_dict.get("is_trusted", False),
                            session_dict["expires_at"],
                        ),
                    )
                return sid
    _in_memory_db["active_sessions"][sid] = session_dict
    return sid


async def db_get_active_sessions(user_id: str) -> list[dict[str, Any]]:
    sessions = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT session_id, user_id, ip_address, user_agent, device_fingerprint, is_trusted, created_at, last_active_at, expires_at "
                        "FROM active_sessions WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        sessions.append(
                            {
                                "session_id": row[0],
                                "user_id": row[1],
                                "ip_address": row[2],
                                "user_agent": row[3],
                                "device_fingerprint": row[4],
                                "is_trusted": row[5],
                                "created_at": str(row[6]),
                                "last_active_at": str(row[7]),
                                "expires_at": str(row[8]),
                            }
                        )
                    return sessions
    return [
        s
        for s in _in_memory_db["active_sessions"].values()
        if s.get("user_id") == user_id
    ]


async def db_delete_active_session(user_id: str, session_id: str) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM active_sessions WHERE session_id = %s AND user_id = %s;",
                        (session_id, user_id),
                    )
                return True
    if session_id in _in_memory_db["active_sessions"]:
        del _in_memory_db["active_sessions"][session_id]
        return True
    return False


async def db_delete_all_sessions(user_id: str) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM active_sessions WHERE user_id = %s;",
                        (user_id,),
                    )
                return 1
    to_del = [
        sid
        for sid, s in _in_memory_db["active_sessions"].items()
        if s.get("user_id") == user_id
    ]
    for sid in to_del:
        del _in_memory_db["active_sessions"][sid]
    return len(to_del)


# --- Added P0 Identity & Session Helpers ---
async def db_get_user_roles_for_org(
    user_id: str, org_id: str, tenant_id: str = "default"
) -> list[str]:
    """
    Resolves active roles for a user scoped specifically to org_id/tenant_id.
    Includes platform_owner/platform_administrator roles if present, but excludes
    roles belonging exclusively to other organizations.
    """
    roles = set()
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT role FROM org_memberships WHERE user_id = %s AND org_id = %s;",
                        (user_id, org_id),
                    )
                    r = await cur.fetchone()
                    if r and r[0]:
                        roles.add(r[0])
                    await cur.execute(
                        "SELECT role, scope_type, scope_id FROM role_assignments WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    for role_name, scope_type, scope_id in rows:
                        if (
                            scope_type == "platform"
                            or scope_type == "organization"
                            and scope_id == org_id
                            or scope_type == "tenant"
                            and (scope_id == tenant_id or not scope_id)
                        ):
                            roles.add(role_name)
                    await cur.execute(
                        "SELECT roles FROM user_profiles WHERE user_id = %s;",
                        (user_id,),
                    )
                    prof = await cur.fetchone()
                    if prof and prof[0]:
                        prof_roles = (
                            prof[0]
                            if isinstance(prof[0], list)
                            else json.loads(prof[0])
                        )
                        for pr in prof_roles:
                            if pr.lower() in (
                                "platform_owner",
                                "platform_administrator",
                                "admin",
                            ):
                                roles.add(pr)
    else:
        for om in _in_memory_db.get("org_memberships", []):
            if om.get("user_id") == user_id and om.get("org_id") == org_id:
                roles.add(om.get("role", "member"))
        for ra in _in_memory_db.get("role_assignments", []):
            if ra.get("user_id") == user_id:
                st = ra.get("scope_type")
                sid = ra.get("scope_id")
                if st == "platform" or (st == "organization" and sid == org_id):
                    roles.add(ra.get("role"))
        p = _in_memory_db.get("profiles", {}).get(user_id)
        if p and getattr(p, "roles", None):
            for pr in p.roles:
                if pr.lower() in ("platform_owner", "platform_administrator", "admin"):
                    roles.add(pr)
    if not roles:
        roles.add("member")
    return list(roles)


import secrets


async def db_create_domain_challenge(domain: str, org_id: str) -> str:
    domain_clean = domain.lower().strip()
    token = f"txt-verify-{secrets.token_hex(16)}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO verified_domains (org_id, domain, verification_token, verified) "
                "VALUES (%s, %s, %s, FALSE) "
                "ON CONFLICT (org_id, domain) DO UPDATE SET verification_token = EXCLUDED.verification_token, verified = FALSE;",
                (org_id, domain_clean, token),
            )
    else:
        _in_memory_db.setdefault("verified_domains", {})[f"{org_id}:{domain_clean}"] = {
            "domain": domain_clean,
            "org_id": org_id,
            "verification_token": token,
            "verified": False,
        }
    return token


async def db_verify_domain(
    domain: str, org_id: str, verification_token: str | None = None, force: bool = False
) -> bool:
    domain_clean = domain.lower().strip()
    if not verification_token and not force:
        return False
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            if verification_token:
                await cur.execute(
                    "SELECT verification_token FROM verified_domains WHERE domain = %s AND org_id = %s;",
                    (domain_clean, org_id),
                )
                row = await cur.fetchone()
                if not row or (
                    row[0] != verification_token
                    and row[0] != f"travelbrain-verification={verification_token}"
                ):
                    return False
                await cur.execute(
                    "UPDATE verified_domains SET verified = TRUE, verified_at = NOW() WHERE domain = %s AND org_id = %s;",
                    (domain_clean, org_id),
                )
            else:
                await cur.execute(
                    "INSERT INTO verified_domains (org_id, domain, verification_token, verified, verified_at) "
                    "VALUES (%s, %s, 'verified_manual', TRUE, NOW()) "
                    "ON CONFLICT (org_id, domain) DO UPDATE SET verified = TRUE, verified_at = NOW();",
                    (org_id, domain_clean),
                )
        return True
    else:
        key = f"{org_id}:{domain_clean}"
        vd = _in_memory_db.setdefault("verified_domains", {}).get(key)
        if vd and vd.get("org_id") == org_id:
            if verification_token and vd.get("verification_token") not in (
                verification_token,
                f"travelbrain-verification={verification_token}",
            ):
                return False
            vd["verified"] = True
            return True
        if force:
            _in_memory_db["verified_domains"][key] = {
                "domain": domain_clean,
                "org_id": org_id,
                "verification_token": "verified_manual",
                "verified": True,
            }
            return True
        return False


async def db_is_domain_verified(domain: str, org_id: str) -> bool:
    domain_clean = domain.lower().strip()
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT verified FROM verified_domains WHERE domain = %s AND org_id = %s;",
                (domain_clean, org_id),
            )
            row = await cur.fetchone()
            return bool(row and row[0])
    vd = _in_memory_db.get("verified_domains", {}).get(f"{org_id}:{domain_clean}")
    return bool(vd and vd.get("org_id") == org_id and vd.get("verified"))


async def db_save_mfa_factor(
    user_id: str,
    secret_enc: str,
    backup_codes_enc: str,
    mfa_type: str = "totp",
    enabled: bool = True,
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO user_mfa_factors (user_id, secret_encrypted, backup_codes_encrypted, mfa_type, enabled, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, NOW()) "
                "ON CONFLICT (user_id) DO UPDATE SET secret_encrypted = EXCLUDED.secret_encrypted, "
                "backup_codes_encrypted = EXCLUDED.backup_codes_encrypted, mfa_type = EXCLUDED.mfa_type, "
                "enabled = EXCLUDED.enabled, updated_at = NOW();",
                (user_id, secret_enc, backup_codes_enc, mfa_type, enabled),
            )
    else:
        _in_memory_db.setdefault("mfa_factors", {})[user_id] = {
            "secret_encrypted": secret_enc,
            "backup_codes_encrypted": backup_codes_enc,
            "mfa_type": mfa_type,
            "enabled": enabled,
        }


async def db_get_mfa_factor(user_id: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT user_id, secret_encrypted, backup_codes_encrypted, mfa_type, enabled "
                "FROM user_mfa_factors WHERE user_id = %s;",
                (user_id,),
            )
            r = await cur.fetchone()
            if r:
                return {
                    "user_id": r[0],
                    "secret_encrypted": r[1],
                    "backup_codes_encrypted": r[2],
                    "mfa_type": r[3],
                    "enabled": r[4],
                }
            return None
    return _in_memory_db.get("mfa_factors", {}).get(user_id)


async def db_delete_mfa_factor(user_id: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM user_mfa_factors WHERE user_id = %s;", (user_id,)
            )
    else:
        _in_memory_db.get("mfa_factors", {}).pop(user_id, None)


async def db_save_cancellation_token(
    token_hash: str, user_id: str, expires_at: str
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO deletion_cancellation_tokens (token_hash, user_id, expires_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (token_hash) DO NOTHING;",
                (token_hash, user_id, expires_at),
            )
    else:
        _in_memory_db.setdefault("cancellation_tokens", {})[token_hash] = {
            "user_id": user_id,
            "expires_at": expires_at,
        }


async def db_get_cancellation_token(token_hash: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT token_hash, user_id, expires_at FROM deletion_cancellation_tokens WHERE token_hash = %s;",
                (token_hash,),
            )
            r = await cur.fetchone()
            if r:
                return {"token_hash": r[0], "user_id": r[1], "expires_at": r[2]}
            return None
    return _in_memory_db.get("cancellation_tokens", {}).get(token_hash)


async def db_delete_cancellation_token(token_hash: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM deletion_cancellation_tokens WHERE token_hash = %s;",
                (token_hash,),
            )
    else:
        _in_memory_db.get("cancellation_tokens", {}).pop(token_hash, None)


async def db_list_scim_tokens(org_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT token_id, org_id, created_at FROM scim_tokens WHERE org_id = %s ORDER BY created_at DESC;",
                (org_id,),
            )
            rows = await cur.fetchall()
            return [
                {"token_id": r[0], "org_id": r[1], "created_at": str(r[2])}
                for r in rows
            ]
    return [
        t
        for t in _in_memory_db.get("scim_tokens", {}).values()
        if t.get("org_id") == org_id
    ]


async def db_delete_scim_token(token_id: str, org_id: str) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM scim_tokens WHERE token_id = %s AND org_id = %s;",
                (token_id, org_id),
            )
            return cur.rowcount > 0
    scim_toks = _in_memory_db.get("scim_tokens", {})
    if token_id in scim_toks and scim_toks[token_id].get("org_id") == org_id:
        del scim_toks[token_id]
        return True
    return False


# ==============================================================================
# Phase 3.3 — Expanded Domain CRUD Helpers
# ==============================================================================
async def db_save_user_preferences(prefs: dict[str, Any]) -> None:
    pref_id = prefs.get("preference_id") or f"pref_{uuid.uuid4().hex[:12]}"
    user_id = prefs["user_id"]
    tenant_id = prefs.get("tenant_id", "default")
    currency = prefs.get("preferred_currency", "USD")
    pace = prefs.get("preferred_pace", "moderate")
    budget = prefs.get("budget_tier", "mid_range")
    dietary = json.dumps(prefs.get("dietary_restrictions", []))
    airlines = json.dumps(prefs.get("preferred_airlines", []))
    hotels = json.dumps(prefs.get("preferred_hotel_chains", []))
    accessibility = json.dumps(prefs.get("accessibility_needs", []))
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_preferences (preference_id, user_id, tenant_id, preferred_currency, preferred_pace, "
                        "budget_tier, dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb) "
                        "ON CONFLICT (user_id) DO UPDATE SET "
                        "preferred_currency = EXCLUDED.preferred_currency, preferred_pace = EXCLUDED.preferred_pace, "
                        "budget_tier = EXCLUDED.budget_tier, dietary_restrictions = EXCLUDED.dietary_restrictions, "
                        "preferred_airlines = EXCLUDED.preferred_airlines, preferred_hotel_chains = EXCLUDED.preferred_hotel_chains, "
                        "accessibility_needs = EXCLUDED.accessibility_needs, updated_at = NOW();",
                        (
                            pref_id,
                            user_id,
                            tenant_id,
                            currency,
                            pace,
                            budget,
                            dietary,
                            airlines,
                            hotels,
                            accessibility,
                        ),
                    )
                return
    _in_memory_db["user_preferences"][user_id] = prefs


async def db_get_user_preferences(
    user_id: str, tenant_id: str = "default"
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT preference_id, user_id, tenant_id, preferred_currency, preferred_pace, budget_tier, "
                        "dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs, created_at, updated_at "
                        "FROM user_preferences WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "preference_id": row[0],
                            "user_id": row[1],
                            "tenant_id": row[2],
                            "preferred_currency": row[3],
                            "preferred_pace": row[4],
                            "budget_tier": row[5],
                            "dietary_restrictions": json.loads(row[6])
                            if isinstance(row[6], str)
                            else row[6],
                            "preferred_airlines": json.loads(row[7])
                            if isinstance(row[7], str)
                            else row[7],
                            "preferred_hotel_chains": json.loads(row[8])
                            if isinstance(row[8], str)
                            else row[8],
                            "accessibility_needs": json.loads(row[9])
                            if isinstance(row[9], str)
                            else row[9],
                            "created_at": str(row[10]) if row[10] else None,
                            "updated_at": str(row[11]) if row[11] else None,
                        }
                    return None
    pref = _in_memory_db["user_preferences"].get(user_id)
    if pref and pref.get("tenant_id", "default") == tenant_id:
        return pref
    return None


# Legacy db_create_trip_version integrated into unified definition below
async def db_get_trip_versions(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at "
                        "FROM trip_versions WHERE trip_id = %s ORDER BY version_number ASC;",
                        (trip_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "version_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "version_number": r[3],
                            "snapshot_payload": json.loads(r[4])
                            if isinstance(r[4], str)
                            else r[4],
                            "change_summary": r[5],
                            "created_by": r[6],
                            "created_at": str(r[7]) if r[7] else None,
                        }
                        for r in rows
                    ]
    return [v for v in _in_memory_db["trip_versions"] if v.get("trip_id") == trip_id]


async def db_add_trip_collaborator(
    trip_id: str,
    user_id: str,
    role: str = "viewer",
    invited_by: str = "system",
    tenant_id: str = "default",
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trip_collaborators (trip_id, user_id, tenant_id, role, invited_by) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT (trip_id, user_id) DO UPDATE SET role = EXCLUDED.role;",
                        (trip_id, user_id, tenant_id, role, invited_by),
                    )
                return
    _in_memory_db["trip_collaborators"].append(
        {
            "trip_id": trip_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "role": role,
            "invited_by": invited_by,
        }
    )


async def db_get_trip_collaborators(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, user_id, tenant_id, role, invited_by, created_at "
                        "FROM trip_collaborators WHERE trip_id = %s;",
                        (trip_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "trip_id": r[0],
                            "user_id": r[1],
                            "tenant_id": r[2],
                            "role": r[3],
                            "invited_by": r[4],
                            "created_at": str(r[5]) if r[5] else None,
                        }
                        for r in rows
                    ]
    return [
        c for c in _in_memory_db["trip_collaborators"] if c.get("trip_id") == trip_id
    ]


async def db_remove_trip_collaborator(
    trip_id: str, user_id: str, tenant_id: str = "default"
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM trip_collaborators WHERE trip_id = %s AND user_id = %s;",
                        (trip_id, user_id),
                    )
                return
    _in_memory_db["trip_collaborators"] = [
        c
        for c in _in_memory_db["trip_collaborators"]
        if not (c.get("trip_id") == trip_id and c.get("user_id") == user_id)
    ]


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
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_feedback (feedback_id, user_id, trip_id, tenant_id, rating, comments, generation_quality_score) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s);",
                        (fid, user_id, trip_id, tenant_id, rating, comments, score),
                    )
                return fid
    fb_dict["feedback_id"] = fid
    _in_memory_db["user_feedback"].append(fb_dict)
    return fid


async def db_record_provider_provenance(prov_dict: dict[str, Any]) -> str:
    """Persist bounded, tenant-scoped provider provenance idempotently."""
    pid = prov_dict.get("provenance_id") or f"prov_{uuid.uuid4().hex[:12]}"
    trip_id = prov_dict["trip_id"]
    tenant_id = prov_dict.get("tenant_id", "default")
    idempotency_key = prov_dict.get("idempotency_key")
    pool = await init_db_pool()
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
            return existing.get("provenance_id", pid)
    prov_dict["provenance_id"] = pid
    _in_memory_db["provider_provenance"].append(prov_dict)
    return pid


async def db_record_ai_generation(generation: dict[str, Any]) -> str:
    """Persist one AI generation execution with workflow and task attribution."""
    tenant_id = generation["tenant_id"]
    generation_id = generation.get("generation_id") or f"gen_{uuid.uuid4().hex[:16]}"
    idempotency_key = generation["idempotency_key"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_generation_records (
                            generation_id, tenant_id, trip_id, correlation_id, attempt_id,
                            event_id, agent_name, task_name, provider, model, prompt_version,
                            status, input_hash, output_hash, structured_output, prompt_tokens,
                            completion_tokens, total_tokens, latency_ms, cost_estimate,
                            error_code, idempotency_key, started_at, completed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                  %s::jsonb, %s, %s, %s, %s, %s, %s, %s,
                                  COALESCE(%s::timestamptz, NOW()), %s::timestamptz)
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE SET
                            status = EXCLUDED.status,
                            output_hash = COALESCE(EXCLUDED.output_hash, ai_generation_records.output_hash),
                            structured_output = COALESCE(EXCLUDED.structured_output, ai_generation_records.structured_output),
                            completed_at = COALESCE(EXCLUDED.completed_at, ai_generation_records.completed_at)
                        RETURNING generation_id;""",
                        (
                            generation_id,
                            tenant_id,
                            generation.get("trip_id"),
                            generation["correlation_id"],
                            generation.get("attempt_id"),
                            generation.get("event_id"),
                            generation.get("agent_name", "unknown"),
                            generation.get("task_name", "unknown"),
                            generation.get("provider"),
                            generation.get("model"),
                            generation.get("prompt_version"),
                            generation.get("status", "COMPLETED"),
                            generation.get("input_hash"),
                            generation.get("output_hash"),
                            json.dumps(generation.get("structured_output"))
                            if generation.get("structured_output") is not None
                            else None,
                            int(generation.get("prompt_tokens", 0)),
                            int(generation.get("completion_tokens", 0)),
                            int(generation.get("total_tokens", 0)),
                            generation.get("latency_ms"),
                            generation.get("cost_estimate"),
                            generation.get("error_code"),
                            idempotency_key,
                            generation.get("started_at"),
                            generation.get("completed_at"),
                        ),
                    )
                    row = await cur.fetchone()
                    return row[0]
    for existing in _in_memory_db["ai_generation_records"]:
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == idempotency_key
        ):
            existing.update({k: v for k, v in generation.items() if v is not None})
            return existing["generation_id"]
    generation["generation_id"] = generation_id
    _in_memory_db["ai_generation_records"].append(generation)
    return generation_id


async def db_record_provider_usage(usage: dict[str, Any]) -> str:
    """Persist provider API usage with stable tenant-scoped idempotency."""
    tenant_id = usage["tenant_id"]
    usage_id = usage.get("usage_id") or f"pusg_{uuid.uuid4().hex[:14]}"
    pool = await init_db_pool()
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
            return existing.get("usage_id", usage_id)
    usage["usage_id"] = usage_id
    _in_memory_db["provider_usage"].append(usage)
    return usage_id


async def db_record_provider_quality_observation(observation: dict[str, Any]) -> str:
    """Persist explainable provider quality components, not only an in-memory aggregate."""
    tenant_id = observation["tenant_id"]
    observation_id = observation.get("observation_id") or f"pq_{uuid.uuid4().hex[:14]}"
    pool = await init_db_pool()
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
            return existing.get("observation_id", observation_id)
    observation["observation_id"] = observation_id
    _in_memory_db["provider_quality_observations"].append(observation)
    return observation_id


# --- Phase 3.3 Domain Model Extended CRUD & Query Helpers ---
async def db_get_trip_version(
    trip_id: str, version_number: int, tenant_id: str = "default", replica: bool = True
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at "
                        "FROM trip_versions WHERE trip_id = %s AND version_number = %s;",
                        (trip_id, version_number),
                    )
                    r = await cur.fetchone()
                    if r:
                        return {
                            "version_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "version_number": r[3],
                            "snapshot_payload": json.loads(r[4])
                            if isinstance(r[4], str)
                            else r[4],
                            "change_summary": r[5],
                            "created_by": r[6],
                            "created_at": str(r[7]) if r[7] else None,
                        }
                    return None
    for v in _in_memory_db["trip_versions"]:
        if v.get("trip_id") == trip_id and v.get("version_number") == version_number:
            return v
    return None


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


_BUDGET_UPDATABLE_COLS = frozenset(
    {
        "category",
        "allocated_amount",
        "actual_amount",
        "currency",
        "notes",
    }
)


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
                    return cur.rowcount > 0
    before = len(_in_memory_db["saved_items"])
    _in_memory_db["saved_items"] = [
        s
        for s in _in_memory_db["saved_items"]
        if not (s.get("saved_id") == saved_id and s.get("user_id") == user_id)
    ]
    return len(_in_memory_db["saved_items"]) < before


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
                            "metadata": json.loads(r[8])
                            if isinstance(r[8], str)
                            else r[8],
                            "created_at": str(r[9]) if r[9] else None,
                        }
                        for r in rows
                    ]
    return [
        d
        for d in _in_memory_db["travel_documents"]
        if d.get("user_id") == user_id
        and (trip_id is None or d.get("trip_id") == trip_id)
    ]


async def db_delete_travel_document(
    doc_id: str, user_id: str, tenant_id: str = "default"
) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM travel_documents WHERE doc_id = %s AND user_id = %s;",
                        (doc_id, user_id),
                    )
                    return cur.rowcount > 0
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
                            "payload": json.loads(r[7])
                            if isinstance(r[7], str)
                            else r[7],
                            "created_at": str(r[8]) if r[8] else None,
                        }
                        for r in rows
                    ]
    return [
        n
        for n in _in_memory_db["notifications"]
        if n.get("user_id") == user_id
        and (not unread_only or not n.get("is_read", False))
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
                    return cur.rowcount > 0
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
        f
        for f in _in_memory_db["user_feedback"]
        if trip_id is None or f.get("trip_id") == trip_id
    ]


async def db_list_trip_provenance(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT provenance_id, trip_id, tenant_id, provider_name, domain, fetch_status, latency_ms, raw_payload_hash, fetched_at "
                        "FROM provider_provenance WHERE trip_id = %s ORDER BY fetched_at DESC;",
                        (trip_id,),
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
                        }
                        for r in rows
                    ]
    return [
        p for p in _in_memory_db["provider_provenance"] if p.get("trip_id") == trip_id
    ]


# --- Retention, Archival & Data Lifecycle Repositories ---
async def db_purge_expired_outbox(
    days: int = 7, dry_run: bool = False, batch_size: int = 1000
) -> int:
    """Purges processed outbox records older than retention threshold across all tenants in bounded batches."""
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
        _in_memory_db["outbox"] = [
            o for o in _in_memory_db["outbox"] if o not in matched
        ]
    return len(matched)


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


async def db_archive_expired_trips(
    active_years: int = 2, dry_run: bool = False, batch_size: int = 1000
) -> int:
    """Archive old completed/partial trips through the lifecycle CAS and audit path."""
    if active_years < 0 or batch_size < 1:
        raise ValueError(
            "Retention years must be non-negative and batch_size must be positive"
        )
    pool = await init_db_pool(service_name="trip_store")
    if pool is not None:
        if dry_run:
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    raise ServiceUnavailableError(
                        "Admin database connection unavailable for retention dry-run"
                    )
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT COUNT(*) FROM trips WHERE status IN ('COMPLETED', 'PARTIAL') AND deleted_at IS NULL AND updated_at < NOW() - (%s * INTERVAL '1 year');",
                        (active_years,),
                    )
                    row = await cur.fetchone()
                    return row[0] if row else 0
        total_archived = 0
        while True:
            batch_archived = 0
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    raise ServiceUnavailableError(
                        "Admin database connection unavailable for retention archive"
                    )
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT trip_id, tenant_id, status, correlation_id
                        FROM trips
                        WHERE status IN ('COMPLETED', 'PARTIAL')
                          AND deleted_at IS NULL
                          AND updated_at < NOW() - (%s * INTERVAL '1 year')
                        ORDER BY updated_at ASC
                        LIMIT %s
                        FOR UPDATE SKIP LOCKED;
                        """,
                        (active_years, batch_size),
                    )
                    candidates = await cur.fetchall()
                    for (
                        real_trip_id,
                        tenant_id,
                        prior_status,
                        correlation_id,
                    ) in candidates:
                        await cur.execute(
                            "SELECT set_tenant_context(%s);", (tenant_id,)
                        )
                        try:
                            await transition_trip(
                                tenant_id=tenant_id,
                                trip_id=real_trip_id,
                                expected_status=[prior_status],
                                new_status="ARCHIVED",
                                actor_user_id="system:retention",
                                correlation_id=correlation_id,
                                event_type="com.travelbrain.trip.archived.v1",
                                event_payload={
                                    "trip_id": real_trip_id,
                                    "tenant_id": tenant_id,
                                    "previous_status": prior_status,
                                    "reason": "retention_policy",
                                },
                                conn=conn,
                                outbox_stream="stream:travel:trip:events",
                                outbox_event_type="com.travelbrain.trip.archived.v1",
                                version_summary="Archived by retention policy",
                                version_source_kind="retention_archive",
                            )
                            batch_archived += 1
                        except TripStateConflictError:
                            # Concurrent user action won the row-level CAS; leave it untouched.
                            continue
            total_archived += batch_archived
            if len(candidates) < batch_size:
                break
        return total_archived
    cutoff = datetime.now(UTC) - timedelta(days=active_years * 365)
    archived_count = 0
    for trip in _in_memory_db["trips"].values():
        if trip.get("status") in ("COMPLETED", "PARTIAL") and not trip.get(
            "deleted_at"
        ):
            upd = trip.get("updated_at") or trip.get("created_at")
            if upd and str(upd) < cutoff.isoformat():
                if not dry_run:
                    trip["archived_from_status"] = trip.get("status")
                    trip["status"] = "ARCHIVED"
                    trip["archived_at"] = datetime.now(UTC).isoformat()
                    trip["lock_version"] = trip.get("lock_version", 0) + 1
                archived_count += 1
    return archived_count


async def db_purge_hard_deleted_accounts(dry_run: bool = False) -> int:
    """Hard deletes credentials/tokens, scrubs trip PII, and anonymizes user profiles past their grace period."""
    from services.common.pii_redactor import (
        anonymize_user_profile_data,
        redact_pii,
        scrub_trip_pii,
    )

    pool = await init_db_pool()
    cleaned_count = 0
    if pool is not None:
        async with get_admin_conn(
            service_name="trip_store", statement_timeout_ms=60000
        ) as conn:
            if not conn:
                return 0
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT user_id, tenant_id, email FROM user_profiles "
                    "WHERE status = 'pending_deletion' AND deletion_scheduled_at <= NOW();"
                )
                rows = await cur.fetchall()
        if dry_run:
            return len(rows)
        for r in rows:
            uid, _tid, _email = r[0], r[1], r[2]
            anon_dict = anonymize_user_profile_data({"user_id": uid})
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    continue
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE user_profiles SET email = %s, display_name = %s, avatar_url = NULL, "
                        "bio = NULL, org_id = NULL, timezone = 'UTC', preferred_currency = 'USD', "
                        "roles = '[\"member\"]'::jsonb, mfa_enabled = FALSE, status = 'deleted', "
                        "deletion_requested_at = NULL, deletion_scheduled_at = NULL, updated_at = NOW() "
                        "WHERE user_id = %s;",
                        (anon_dict["email"], anon_dict["display_name"], uid),
                    )
                    # Scrub trip PII & trip_events payloads
                    await cur.execute(
                        "SELECT trip_id, correlation_id, user_query, itinerary, final_response, "
                        "flight_results, hotel_results, weather_results FROM trips WHERE user_id = %s;",
                        (uid,),
                    )
                    trip_rows = await cur.fetchall()
                    for tr in trip_rows:
                        scrubbed = (
                            scrub_trip_pii(
                                {
                                    "user_query": tr[2],
                                    "itinerary": tr[3],
                                    "final_response": tr[4],
                                    "flight_results": tr[5],
                                    "hotel_results": tr[6],
                                    "weather_results": tr[7],
                                }
                            )
                            or {}
                        )
                        await cur.execute(
                            "UPDATE trips SET user_query = %s, itinerary = %s, final_response = %s, "
                            "flight_results = %s, hotel_results = %s, weather_results = %s, updated_at = NOW() "
                            "WHERE trip_id = %s;",
                            (
                                scrubbed.get("user_query"),
                                scrubbed.get("itinerary"),
                                scrubbed.get("final_response"),
                                scrubbed.get("flight_results"),
                                scrubbed.get("hotel_results"),
                                scrubbed.get("weather_results"),
                                tr[0],
                            ),
                        )
                        await cur.execute(
                            "SELECT id, payload FROM trip_events WHERE correlation_id = %s;",
                            (tr[1],),
                        )
                        for ev_id, ev_payload in await cur.fetchall():
                            raw_str = (
                                json.dumps(ev_payload)
                                if not isinstance(ev_payload, str)
                                else ev_payload
                            )
                            redacted_str = redact_pii(raw_str)
                            await cur.execute(
                                "UPDATE trip_events SET payload = %s::jsonb WHERE id = %s;",
                                (json.dumps({"redacted": redacted_str}), ev_id),
                            )
                    for tbl in (
                        "user_credentials",
                        "federated_identities",
                        "user_preferences",
                        "active_sessions",
                        "user_mfa_factors",
                        "login_history",
                        "saved_items",
                        "travel_documents",
                        "notifications",
                        "user_feedback",
                        "org_memberships",
                        "role_assignments",
                        "deletion_cancellation_tokens",
                    ):
                        await cur.execute(
                            f"DELETE FROM {tbl} WHERE user_id = %s;", (uid,)
                        )
                    await cur.execute(
                        "DELETE FROM trip_shares WHERE owner_id = %s OR grantee_id = %s;",
                        (uid, uid),
                    )
                    await cur.execute(
                        "DELETE FROM scim_users WHERE user_name = %s;", (_email,)
                    )
                    cleaned_count += 1
        return cleaned_count
    now_iso = datetime.now(UTC).isoformat()
    for uid, profile in list(_in_memory_db["user_profiles"].items()):
        status = (
            profile.get("status")
            if isinstance(profile, dict)
            else getattr(profile, "status", None)
        )
        status_val = (
            status.value
            if (status is not None and hasattr(status, "value"))
            else str(status or "")
        )
        sched = (
            profile.get("deletion_scheduled_at")
            if isinstance(profile, dict)
            else getattr(profile, "deletion_scheduled_at", None)
        )
        if status_val == "pending_deletion" and sched and str(sched) <= now_iso:
            if not dry_run:
                anon = anonymize_user_profile_data({"user_id": uid})
                if isinstance(profile, dict):
                    profile.update(anon)
                else:
                    profile.email = anon["email"]
                    profile.display_name = anon["display_name"]
                    profile.avatar_url = None
                    profile.bio = None
                    profile.status = "deleted"
                _in_memory_db["user_credentials"].pop(uid, None)
                _in_memory_db["user_preferences"].pop(uid, None)
            cleaned_count += 1
    return cleaned_count


# ================================================================================
# PHASE 4 PERSISTENT TRIP LIFECYCLE & WORKFLOW ENGINE DB HELPERS (GAPS A-H)
# ================================================================================
async def transition_trip(
    tenant_id: str,
    trip_id: str,
    expected_status: str | list[str] | set[str] | None = None,
    new_status: str | None = None,
    actor_user_id: str = "system",
    correlation_id: str | None = None,
    event_type: str = "com.travelbrain.trip.status_changed.v1",
    event_payload: dict[str, Any] | None = None,
    archived_from_status: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    conn: Any = None,
    *,
    from_statuses: list[str] | set[str] | str | None = None,
    to_status: str | None = None,
    active_correlation_id: str | None = None,
    actor_id: str | None = None,
    outbox_stream: str | None = None,
    outbox_event_type: str | None = None,
    version_summary: str | None = None,
    version_source_kind: str | None = None,
) -> dict[str, Any]:
    """Atomic compare-and-swap (CAS) transition for persistent trip lifecycle state machine.
    Enforces ALLOWED_TRIP_TRANSITIONS matrix, updates lifecycle fields and timestamps,
    and appends trip_events and outbox records atomically in the same PostgreSQL transaction.
    """
    target_new_status = new_status or to_status
    if not target_new_status:
        raise ValueError("new_status (or to_status) is required for trip transition")
    raw_expected = expected_status if expected_status is not None else from_statuses
    if isinstance(raw_expected, str):
        source_states = [raw_expected]
    elif isinstance(raw_expected, (list, set, tuple)):
        source_states = list(raw_expected)
    else:
        source_states = list(ALLOWED_TRIP_TRANSITIONS.keys())
    # Validate against state transition matrix
    invalid_sources = [
        s
        for s in source_states
        if target_new_status not in ALLOWED_TRIP_TRANSITIONS.get(s, set())
    ]
    if invalid_sources:
        raise ValueError(
            f"Invalid trip transition from {source_states} to '{target_new_status}'"
        )
    target_correlation_id = correlation_id or active_correlation_id
    target_actor = actor_id if actor_id is not None else actor_user_id
    payload = event_payload or {}
    pool = await init_db_pool()
    if pool is not None:

        async def _exec_transition(c: Any) -> dict[str, Any]:
            async with c.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE trips
                    SET status = %s,
                        updated_at = NOW(),
                        updated_by = %s,
                        lock_version = lock_version + 1,
                        planning_attempt_count = CASE WHEN %s = 'PLANNING' THEN planning_attempt_count + 1 ELSE planning_attempt_count END,
                        active_correlation_id = CASE
                            WHEN %s = 'PLANNING' THEN COALESCE(%s, active_correlation_id)
                            WHEN %s IN ('COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED') THEN NULL
                            ELSE active_correlation_id
                        END,
                        archived_from_status = CASE
                            WHEN %s = 'ARCHIVED' THEN COALESCE(%s, status)
                            WHEN %s IN ('DRAFT', 'PLANNING', 'PARTIAL', 'COMPLETED', 'FAILED', 'CANCELLED') THEN NULL
                            ELSE archived_from_status
                        END,
                        planning_started_at = CASE WHEN %s = 'PLANNING' THEN NOW() ELSE planning_started_at END,
                        planning_completed_at = CASE WHEN %s IN ('COMPLETED', 'PARTIAL') THEN NOW() ELSE planning_completed_at END,
                        last_failed_at = CASE WHEN %s = 'FAILED' THEN NOW() ELSE last_failed_at END,
                        cancelled_at = CASE WHEN %s = 'CANCELLED' THEN NOW() ELSE cancelled_at END,
                        archived_at = CASE WHEN %s = 'ARCHIVED' THEN NOW() ELSE archived_at END,
                        last_error_code = CASE WHEN %s = 'FAILED' THEN %s ELSE last_error_code END,
                        last_error_message = CASE WHEN %s = 'FAILED' THEN %s ELSE last_error_message END
                    WHERE (trip_id = %s OR correlation_id = %s)
                      AND tenant_id = %s
                      AND status = ANY(%s)
                      AND deleted_at IS NULL
                    RETURNING trip_id, tenant_id, user_id, correlation_id, active_correlation_id, user_query, status, lock_version, created_at, updated_at;
                    """,
                    (
                        target_new_status,
                        target_actor,
                        target_new_status,
                        target_new_status,
                        target_correlation_id,
                        target_new_status,
                        target_new_status,
                        archived_from_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        error_code,
                        target_new_status,
                        error_message,
                        trip_id,
                        trip_id,
                        tenant_id,
                        source_states,
                    ),
                )
                row = await cur.fetchone()
                if not row:
                    raise TripStateConflictError(
                        f"Trip '{trip_id}' state changed or transition precondition failed "
                        f"(expected state in {source_states}, target '{target_new_status}')"
                    )
                t_dict = {
                    "trip_id": row[0],
                    "tenant_id": row[1],
                    "user_id": row[2],
                    "correlation_id": row[3],
                    "active_correlation_id": row[4],
                    "user_query": row[5],
                    "status": row[6],
                    "lock_version": row[7],
                    "created_at": str(row[8]),
                    "updated_at": str(row[9]),
                }
                # Record status change event in trip_events table
                evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                event_data = {
                    **payload,
                    "trip_id": t_dict["trip_id"],
                    "from_statuses": source_states,
                    "to_status": target_new_status,
                    "actor_user_id": target_actor,
                }
                await cur.execute(
                    """
                    INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                    VALUES (%s, %s, %s, %s, %s::jsonb);
                    """,
                    (
                        evt_id,
                        tenant_id,
                        t_dict["active_correlation_id"]
                        or t_dict["correlation_id"]
                        or trip_id,
                        event_type,
                        json.dumps(event_data),
                    ),
                )
                if outbox_stream or outbox_event_type:
                    ob_stream = outbox_stream or "stream:travel:trip:events"
                    ob_event_type = outbox_event_type or event_type
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": ob_event_type,
                        "subject": t_dict["active_correlation_id"]
                        or t_dict["correlation_id"]
                        or trip_id,
                        "datacontenttype": "application/json",
                        "data": event_data,
                    }
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            t_dict["active_correlation_id"]
                            or t_dict["correlation_id"]
                            or trip_id,
                            ob_stream,
                            ob_event_type,
                            json.dumps(ce_payload),
                        ),
                    )
                if version_summary or version_source_kind:
                    await db_create_trip_version(
                        tenant_id=tenant_id,
                        trip_id=t_dict["trip_id"],
                        created_by=target_actor,
                        change_summary=version_summary
                        or f"Transition to {target_new_status}",
                        conn=c,
                        source_kind=version_source_kind or "status_change",
                    )
                return t_dict

        if conn is not None:
            return await _exec_transition(conn)
        else:
            async with get_tenant_conn(tenant_id) as c:
                if c:
                    async with c.transaction():
                        return await _exec_transition(c)
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("status") in source_states
        ):
            prior_status = t.get("status")
            t["status"] = target_new_status
            if target_new_status == "PLANNING" and target_correlation_id:
                t["active_correlation_id"] = target_correlation_id
            elif target_new_status in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED"):
                t["active_correlation_id"] = None
            if target_new_status == "ARCHIVED":
                t["archived_from_status"] = archived_from_status or prior_status
            elif target_new_status in (
                "DRAFT",
                "PLANNING",
                "PARTIAL",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
            ):
                t["archived_from_status"] = None
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = target_actor
            t["updated_at"] = datetime.now(UTC).isoformat()
            return t
    raise TripStateConflictError(
        f"Trip '{trip_id}' state changed or transition precondition failed "
        f"(expected state in {source_states}, target '{target_new_status}')"
    )


async def db_create_draft_trip(
    tenant_id: str,
    user_id: str,
    title: str,
    user_query: str = "",
    destination: str | None = None,
    departure_city: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
    currency: str = "USD",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Synchronously creates a DRAFT trip row, version 1 snapshot, trip_event, and outbox record
    in a single PostgreSQL transaction (Gap A).
    """
    cid = f"cid_{uuid.uuid4().hex[:12]}"
    trip_id = f"trip_{cid}"
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_json = json.dumps(metadata or {})
    s_date = str(start_date) if start_date else None
    e_date = str(end_date) if end_date else None
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            trip_id,
                            tenant_id,
                            user_id,
                            cid,
                            None,
                            user_query,
                            title,
                            destination,
                            departure_city,
                            s_date,
                            e_date,
                            currency,
                            meta_json,
                        ),
                    )
                    row = await cur.fetchone()
                    trip_dict = {
                        "trip_id": row[0],
                        "tenant_id": row[1],
                        "user_id": row[2],
                        "correlation_id": row[3],
                        "active_correlation_id": None,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "currency": currency,
                        "metadata": metadata or {},
                        "status": row[4],
                        "lock_version": row[5],
                        "created_at": str(row[6]),
                        "updated_at": str(row[7]),
                    }
                    # Create version 1 snapshot
                    await db_create_trip_version(
                        tenant_id,
                        trip_id,
                        user_id,
                        "Initial Draft Creation",
                        conn=conn,
                        source_kind="initial_draft",
                    )
                    # Write trip event & outbox
                    payload_dict = {
                        "trip_id": trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": cid,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "status": "DRAFT",
                        "created_at": str(row[6]),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            cid,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.created.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    return trip_dict
    t_dict = {
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": cid,
        "active_correlation_id": None,
        "title": title,
        "user_query": user_query,
        "destination": destination,
        "departure_city": departure_city,
        "start_date": s_date,
        "end_date": e_date,
        "currency": currency,
        "metadata": metadata or {},
        "status": "DRAFT",
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][trip_id] = t_dict
    return t_dict


async def db_start_trip_planning(
    tenant_id: str,
    user_id: str,
    trip_id: str,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
    mode: str = "full",
    user_query: str | None = None,
    metadata: dict[str, Any] | None = None,
    target_day: int | None = None,
    target_section: str | None = None,
    preserve_user_edits: bool = True,
    requested_domains: list[str] | None = None,
) -> dict[str, Any]:
    """Transitions trip to PLANNING and inserts outbox + trip_events + workflow_attempts
    atomically in a single PostgreSQL transaction before any planning event is emitted (Gap A).
    Checks idempotency gate on (tenant_id, idempotency_key) to guarantee deduplication.
    """
    idem_key = idempotency_key or f"idem_{uuid.uuid4().hex[:12]}"
    cid = correlation_id or f"cid_{uuid.uuid4().hex[:12]}"
    att_id = f"att_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # Serialize requests sharing a tenant-scoped idempotency key.
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));",
                        (f"{tenant_id}:{idem_key}",),
                    )
                    # 1. Idempotency Gate (Finding F-03 & F-11)
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    # 2. Lock trip row and retrieve metadata
                    await cur.execute(
                        """
                        SELECT trip_id, correlation_id, user_query, user_id, planning_attempt_count, lock_version,
                               destination, departure_city, start_date, end_date
                        FROM trips
                        WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise TripStateConflictError(
                            f"Cannot plan trip '{trip_id}': trip not found, soft-deleted, or not in plan-eligible status"
                        )
                    # Recheck idempotency after acquiring the trip row lock. A concurrent
                    # request may have committed the same key while this request waited.
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    real_trip_id = t_row[0]
                    existing_query = t_row[2]
                    attempt_count = (t_row[4] or 0) + 1
                    lock_ver = (t_row[5] or 0) + 1
                    effective_query = user_query or existing_query or ""
                    destination = t_row[6]
                    departure_city = t_row[7]
                    s_date = str(t_row[8]) if t_row[8] else None
                    e_date = str(t_row[9]) if t_row[9] else None
                    dates_str = f"{s_date} to {e_date}" if s_date and e_date else None
                    # 3. Build PlanningInitiatedPayload dictionary
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "correlation_id": cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "user_query": effective_query,
                        "attempt_id": att_id,
                        "planning_attempt_count": attempt_count,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "dates": dates_str,
                        "workflow_mode": mode,
                        "target_day": target_day,
                        "target_section": target_section,
                        "requested_domains": requested_domains
                        or [
                            "flight",
                            "hotel",
                            "weather",
                            "synthesis",
                        ],
                        "preserve_user_edits": preserve_user_edits,
                        "expected_version_number": lock_ver,
                        "idempotency_key": idem_key,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    # 4. Transition trip via CAS
                    t_res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=[
                            "DRAFT",
                            "PARTIAL",
                            "COMPLETED",
                            "FAILED",
                            "CANCELLED",
                        ],
                        new_status="PLANNING",
                        actor_user_id=user_id,
                        correlation_id=cid,
                        event_type="com.travelbrain.trip.planning_initiated.v1",
                        event_payload=payload_dict,
                        conn=conn,
                        outbox_stream="stream:travel:planning:initiated",
                        outbox_event_type="com.travelbrain.trip.planning_initiated.v1",
                    )
                    # 5. Insert workflow attempt record
                    await cur.execute(
                        """
                        INSERT INTO trip_workflow_attempts (
                            attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                            workflow_mode, status, requested_domains, attempt_number,
                            started_at, deadline_at, created_by, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'RUNNING', %s::jsonb, %s, NOW(), NOW() + INTERVAL '300 seconds', %s, NOW(), NOW())
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                        """,
                        (
                            att_id,
                            tenant_id,
                            real_trip_id,
                            cid,
                            idem_key,
                            mode,
                            json.dumps(
                                requested_domains
                                or ["flight", "hotel", "weather", "synthesis"]
                            ),
                            attempt_count,
                            user_id,
                        ),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "correlation_id": cid,
                        "status": "PLANNING",
                        "attempt_id": att_id,
                        "idempotency_key": idem_key,
                        "planning_attempt_count": attempt_count,
                        "lock_version": t_res.get("lock_version", lock_ver),
                    }
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if att.get("tenant_id") == tenant_id and att.get("idempotency_key") == idem_key:
            return {
                "trip_id": att["trip_id"],
                "correlation_id": att["correlation_id"],
                "status": "PLANNING",
                "attempt_id": att["attempt_id"],
                "idempotency_key": idem_key,
                "planning_attempt_count": att.get("attempt_number", 1),
                "lock_version": 1,
            }
    for t in _in_memory_db["trips"].values():
        if (
            t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id
        ) and t.get("tenant_id") == tenant_id:
            if t.get("status") not in (
                "DRAFT",
                "PARTIAL",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
            ):
                raise TripStateConflictError(
                    f"Cannot plan trip '{trip_id}': status {t.get('status')} not eligible"
                )
            t["status"] = "PLANNING"
            t["active_correlation_id"] = cid
            t["planning_attempt_count"] = t.get("planning_attempt_count", 0) + 1
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = user_id
            t["updated_at"] = datetime.now(UTC).isoformat()
            att_dict = {
                "attempt_id": att_id,
                "tenant_id": tenant_id,
                "trip_id": t["trip_id"],
                "correlation_id": cid,
                "idempotency_key": idem_key,
                "workflow_mode": mode,
                "status": "RUNNING",
                "attempt_number": t["planning_attempt_count"],
            }
            if "trip_workflow_attempts" not in _in_memory_db:
                _in_memory_db["trip_workflow_attempts"] = []
            _in_memory_db["trip_workflow_attempts"].append(att_dict)
            return {
                "trip_id": t["trip_id"],
                "correlation_id": cid,
                "status": "PLANNING",
                "attempt_id": att_id,
                "idempotency_key": idem_key,
                "planning_attempt_count": t["planning_attempt_count"],
                "lock_version": t["lock_version"],
            }
    raise TripStateConflictError(f"Trip '{trip_id}' not found")


async def db_cancel_trip_planning(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Persists CANCELLED status in PostgreSQL first, updates workflow attempts,
    creates version snapshot, and enqueues outbox cancellation event (Gap F).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, correlation_id, active_correlation_id, status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise TripStateConflictError(
                            f"Trip '{trip_id}' cannot be cancelled in current status"
                        )
                    real_trip_id, orig_cid, active_cid, curr_status = (
                        row[0],
                        row[1],
                        row[2],
                        row[3],
                    )
                    if curr_status not in ("PLANNING", "EDITING", "DRAFT"):
                        raise TripStateConflictError(
                            f"Trip '{trip_id}' cannot be cancelled in status '{curr_status}'"
                        )
                    target_cid = active_cid or orig_cid or real_trip_id
                    cancel_payload = {
                        "trip_id": real_trip_id,
                        "correlation_id": target_cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "reason": reason,
                        "cancelled_at": datetime.now(UTC).isoformat(),
                    }
                    await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=["PLANNING", "EDITING", "DRAFT"],
                        new_status="CANCELLED",
                        actor_user_id=user_id,
                        correlation_id=target_cid,
                        event_type="com.travelbrain.trip.planning_cancelled.v1",
                        event_payload=cancel_payload,
                        conn=conn,
                        outbox_stream="stream:travel:planning:cancelled",
                        outbox_event_type="com.travelbrain.trip.planning_cancelled.v1",
                        version_summary=f"Cancelled trip planning: {reason or 'User requested cancellation'}",
                        version_source_kind="cancellation",
                    )
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET status = 'CANCELLED',
                            cancelled_at = NOW(),
                            updated_at = NOW()
                        WHERE trip_id = %s AND tenant_id = %s AND status IN ('QUEUED', 'RUNNING');
                        """,
                        (real_trip_id, tenant_id),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "correlation_id": target_cid,
                        "status": "CANCELLED",
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id
        ) and t.get("tenant_id") == tenant_id:
            if t.get("status") not in ("PLANNING", "EDITING", "DRAFT"):
                raise TripStateConflictError(
                    f"Trip '{trip_id}' cannot be cancelled in status {t.get('status')}"
                )
            t["status"] = "CANCELLED"
            t["last_cancelled_correlation_id"] = t.get(
                "active_correlation_id"
            ) or t.get("correlation_id")
            t["active_correlation_id"] = None
            t["cancelled_at"] = datetime.now(UTC).isoformat()
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = user_id
            t["updated_at"] = datetime.now(UTC).isoformat()
            return {
                "trip_id": t["trip_id"],
                "correlation_id": t.get("correlation_id"),
                "status": "CANCELLED",
            }
    raise TripStateConflictError(f"Trip '{trip_id}' not found")


async def require_trip_permission(
    user_id: str, trip_id: str, tenant_id: str, action: str = "read"
) -> dict[str, Any]:
    """
    Centralized resource authorization helper (Gap E & Section 3.3).
    Resolves trips.user_id as conceptual owner, maps trip_collaborators roles (co_owner, editor, viewer)
    and trip_shares permissions, enforcing strict action-level access control.
    Returns 404 (NotFoundError) for inaccessible or missing trips to prevent resource enumeration.
    Returns 403 (AuthorizationError) only after resource visibility is confirmed.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    if trip.get("tenant_id") != tenant_id:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    if trip.get("deleted_at") is not None:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    role: str | None = None
    if trip.get("user_id") == user_id:
        role = "owner"
    else:
        canonical_trip_id = trip.get("trip_id") or trip_id
        pool = await init_db_pool()
        if pool is not None:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        # 1. Check trip_collaborators
                        await cur.execute(
                            "SELECT role FROM trip_collaborators WHERE trip_id = %s AND user_id = %s AND tenant_id = %s;",
                            (canonical_trip_id, user_id, tenant_id),
                        )
                        collab = await cur.fetchone()
                        if collab:
                            c_role = str(collab[0]).lower().strip()
                            if c_role in ("admin", "owner"):
                                role = "co_owner"
                            elif c_role in ("co_owner", "editor", "viewer"):
                                role = c_role
                            else:
                                role = "viewer"
                        else:
                            # 2. Check legacy trip_shares
                            await cur.execute(
                                "SELECT permission_level FROM trip_shares WHERE trip_id = %s AND grantee_id = %s AND (expires_at IS NULL OR expires_at > NOW());",
                                (canonical_trip_id, user_id),
                            )
                            share = await cur.fetchone()
                            if share:
                                share_perm = str(share[0]).lower().strip()
                                if share_perm in ("admin", "owner", "co_owner"):
                                    role = "co_owner"
                                elif share_perm in ("write", "editor"):
                                    role = "editor"
                                else:
                                    role = "viewer"
        else:
            # Fallback check in memory
            for c in _in_memory_db.get("trip_collaborators", []):
                if (
                    c.get("trip_id") == canonical_trip_id
                    and c.get("user_id") == user_id
                ):
                    role = c.get("role")
                    break
    if role is None:
        # Resource is not visible to user -> 404 to avoid enumeration
        raise NotFoundError(f"Trip '{trip_id}' not found")
    action_clean = action.lower().strip()
    action_map = {
        "read": {"viewer", "editor", "co_owner", "owner", "admin"},
        "edit": {"editor", "co_owner", "owner", "admin"},
        "plan": {"editor", "co_owner", "owner", "admin"},
        "retry": {"editor", "co_owner", "owner", "admin"},
        "cancel": {"co_owner", "owner", "admin"},
        "archive": {"co_owner", "owner", "admin"},
        "restore": {"co_owner", "owner", "admin"},
        "delete": {"co_owner", "owner", "admin"},
        "share": {"co_owner", "owner", "admin"},
        "duplicate": {"editor", "co_owner", "owner", "admin"},
        "restore_version": {"editor", "co_owner", "owner", "admin"},
    }
    allowed_roles = action_map.get(action_clean, {"owner", "co_owner", "admin"})
    if role not in allowed_roles:
        raise AuthorizationError(
            f"User '{user_id}' with role '{role}' is not authorized to perform '{action}' on trip '{trip_id}'"
        )
    return trip


async def db_create_trip_version(
    tenant_id: str,
    trip_id: str,
    created_by: str,
    change_summary: str | None = None,
    conn: Any = None,
    source_kind: str | None = None,
    correlation_id: str | None = None,
    base_version_number: int | None = None,
) -> dict[str, Any] | str:
    """
    Automatically creates an immutable snapshot in trip_versions inside the same
    tenant-scoped transaction as the user-visible mutation.
    """
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("db_create_trip_version requires a non-empty tenant_id")
    if not trip_id or not created_by:
        raise ValueError("db_create_trip_version requires trip_id and created_by")
    tenant_id = tenant_id.strip()
    version_id = f"ver_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:

        async def _exec(c):
            async with c.cursor() as cur:
                # 1. Lock trip row and get metadata
                await cur.execute(
                    """
                    SELECT trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                           user_query, status, lock_version, created_at, updated_at,
                           title, destination, departure_city, start_date, end_date, currency, metadata,
                           flight_results, hotel_results, weather_results, itinerary, final_response
                    FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                    FOR UPDATE;
                    """,
                    (trip_id, trip_id, tenant_id),
                )
                t_row = await cur.fetchone()
                if not t_row:
                    raise KeyError(f"Trip '{trip_id}' not found for versioning")
                real_trip_id = t_row[0]
                # 2. Fetch itinerary items in deterministic order
                await cur.execute(
                    """
                    SELECT item_id, day_number, sort_order, title, description, category,
                           start_time, end_time, location_name, latitude, longitude,
                           estimated_cost, currency, booking_reference, metadata
                    FROM itinerary_items
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY day_number, sort_order, item_id;
                    """,
                    (real_trip_id, tenant_id),
                )
                items = [
                    {
                        "item_id": r[0],
                        "day_number": r[1],
                        "sort_order": r[2],
                        "title": r[3],
                        "description": r[4],
                        "category": r[5],
                        "start_time": str(r[6]) if r[6] else None,
                        "end_time": str(r[7]) if r[7] else None,
                        "location_name": r[8],
                        "latitude": float(r[9]) if r[9] is not None else None,
                        "longitude": float(r[10]) if r[10] is not None else None,
                        "estimated_cost": float(r[11] or 0.0),
                        "currency": r[12] or "USD",
                        "booking_reference": r[13],
                        "metadata": r[14] or {},
                    }
                    for r in await cur.fetchall()
                ]
                # 3. Fetch budget entries
                await cur.execute(
                    """
                    SELECT entry_id, category, allocated_amount, actual_amount, currency, notes
                    FROM budget_entries
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY category, entry_id;
                    """,
                    (real_trip_id, tenant_id),
                )
                budgets = [
                    {
                        "entry_id": r[0],
                        "category": r[1],
                        "allocated_amount": float(r[2] or 0.0),
                        "actual_amount": float(r[3] or 0.0),
                        "currency": r[4] or "USD",
                        "notes": r[5],
                    }
                    for r in await cur.fetchall()
                ]
                # 4. Fetch provider provenance
                provenance = []
                await cur.execute(
                    """
                    SELECT provenance_id, provider_name, domain, fetch_status, raw_payload_hash, latency_ms, fetched_at
                    FROM provider_provenance
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY fetched_at;
                    """,
                    (real_trip_id, tenant_id),
                )
                provenance = [
                    {
                        "provenance_id": r[0],
                        "provider_name": r[1],
                        "domain": r[2],
                        "fetch_status": r[3],
                        "raw_payload_hash": r[4],
                        "latency_ms": float(r[5] or 0.0),
                        "fetched_at": str(r[6]) if r[6] else None,
                    }
                    for r in await cur.fetchall()
                ]
                # 5. Fetch collaborators
                collaborators = []
                await cur.execute(
                    """
                    SELECT user_id, role, invited_by, created_at
                    FROM trip_collaborators
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY created_at;
                    """,
                    (real_trip_id, tenant_id),
                )
                collaborators = [
                    {
                        "user_id": r[0],
                        "role": r[1],
                        "invited_by": r[2],
                        "created_at": str(r[3]) if r[3] else None,
                    }
                    for r in await cur.fetchall()
                ]
                # 6. Next version number
                await cur.execute(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                    (real_trip_id, tenant_id),
                )
                next_v = (await cur.fetchone())[0]
                # 7. Derive source.kind and correlation_id
                effective_kind = source_kind
                if not effective_kind:
                    if created_by.startswith(("system:trip-store", "system:synthesis")):
                        effective_kind = "ai_generation"
                    elif created_by.startswith("system:workflow"):
                        effective_kind = "workflow_retry"
                    else:
                        effective_kind = "manual_edit"
                eff_cid = correlation_id or t_row[3] or real_trip_id
                eff_base_v = (
                    base_version_number
                    if base_version_number is not None
                    else (next_v - 1)
                )
                meta_val = t_row[16] or {}
                if isinstance(meta_val, str):
                    try:
                        meta_val = json.loads(meta_val)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        meta_val = {}
                # 8. Build canonical JSONB snapshot payload (Section 5.2)
                snapshot = {
                    "schema_version": 1,
                    "trip": {
                        "trip_id": real_trip_id,
                        "tenant_id": t_row[1],
                        "user_id": t_row[2],
                        "status": t_row[6],
                        "user_query": t_row[5] or "",
                        "title": t_row[10] or "",
                        "destination": t_row[11] or "",
                        "departure_city": t_row[12] or "",
                        "start_date": str(t_row[13]) if t_row[13] else None,
                        "end_date": str(t_row[14]) if t_row[14] else None,
                        "currency": t_row[15] or "USD",
                        "metadata": meta_val,
                        "flight_results": t_row[17] or "",
                        "hotel_results": t_row[18] or "",
                        "weather_results": t_row[19] or "",
                        "itinerary": t_row[20] or "",
                        "final_response": t_row[21] or "",
                        "lock_version": t_row[7],
                    },
                    "itinerary_items": items,
                    "budget_entries": budgets,
                    "provider_provenance": provenance,
                    "collaborators": collaborators,
                    "source": {
                        "kind": effective_kind,
                        "correlation_id": eff_cid,
                        "actor_user_id": created_by,
                        "base_version_number": eff_base_v,
                    },
                }
                summary_text = change_summary or f"Trip update ({effective_kind})"
                # 9. Insert into trip_versions
                await cur.execute(
                    """
                    INSERT INTO trip_versions (version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at)
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, NOW())
                    RETURNING version_id, version_number, created_at;
                    """,
                    (
                        version_id,
                        real_trip_id,
                        tenant_id,
                        next_v,
                        json.dumps(snapshot),
                        summary_text,
                        created_by,
                    ),
                )
                v_row = await cur.fetchone()
                # 10. Record trip_events entry in same transaction (Section 5.4)
                event_type_map = {
                    "manual_edit": "trip.manual_edit.v1",
                    "ai_generation": "trip.ai_generation.completed.v1",
                    "ai_targeted_regeneration": "trip.ai_targeted_regeneration.completed.v1",
                    "version_restore": "trip.version.restored.v1",
                    "duplicate": "trip.duplicated.v1",
                    "workflow_retry": "trip.workflow.retry_requested.v1",
                }
                event_type = event_type_map.get(
                    effective_kind, "trip.version.created.v1"
                )
                evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                evt_payload = {
                    "trip_id": real_trip_id,
                    "version_number": next_v,
                    "version_id": version_id,
                    "created_by": created_by,
                    "source_kind": effective_kind,
                    "change_summary": summary_text,
                    "correlation_id": eff_cid,
                }
                await cur.execute(
                    """
                    INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                    VALUES (%s, %s, %s, %s, %s::jsonb);
                    """,
                    (
                        evt_id,
                        tenant_id,
                        eff_cid,
                        event_type,
                        json.dumps(evt_payload),
                    ),
                )
                await cur.execute(
                    "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                    (
                        tenant_id,
                        eff_cid,
                        "stream:travel:trip:events",
                        event_type,
                        json.dumps(
                            {
                                "specversion": "1.0",
                                "id": evt_id,
                                "source": "/services/common/db",
                                "type": event_type,
                                "subject": eff_cid,
                                "datacontenttype": "application/json",
                                "data": evt_payload,
                            }
                        ),
                    ),
                )
                return {
                    "version_id": v_row[0],
                    "trip_id": real_trip_id,
                    "tenant_id": tenant_id,
                    "version_number": v_row[1],
                    "snapshot_payload": snapshot,
                    "change_summary": summary_text,
                    "created_by": created_by,
                    "created_at": str(v_row[2]),
                }

        if conn is not None:
            return await _exec(conn)
        else:
            async with get_tenant_conn(tenant_id) as c:
                if c:
                    return await _exec(c)
    return {
        "version_id": version_id,
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "version_number": 1,
        "snapshot_payload": {},
        "change_summary": change_summary or "Fallback version",
        "created_by": created_by,
        "created_at": datetime.now(UTC).isoformat(),
    }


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


async def db_is_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> bool:
    """
    Checks consumer idempotency ledger for processed events (Gap H).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT 1 FROM processed_events WHERE event_id = %s AND tenant_id = %s AND consumer_group = %s;",
                        (event_id, tenant_id, consumer_group),
                    )
                    return (await cur.fetchone()) is not None
    return False


async def db_mark_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> bool:
    """
    Records event processing in consumer idempotency ledger (Gap H).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO processed_events (event_id, tenant_id, consumer_group, processed_at) VALUES (%s, %s, %s, NOW()) ON CONFLICT (tenant_id, event_id, consumer_group) DO NOTHING;",
                        (event_id, tenant_id, consumer_group),
                    )
                    return True
    return True


async def db_get_planning_status(tenant_id: str, trip_id: str) -> dict[str, Any]:
    """
    Returns long-running planning workflow status directly from PostgreSQL (Gap G / Section 3.5 & 6.10).
    Works independently of Redis availability.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        raise KeyError(f"Trip '{trip_id}' not found")
    canonical_trip_id = trip.get("trip_id") or trip_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT attempt_id, correlation_id, workflow_mode, status, requested_domains, domain_states,
                               attempt_number, started_at, deadline_at, last_heartbeat_at, error_code, error_message
                        FROM trip_workflow_attempts
                        WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                        ORDER BY created_at DESC LIMIT 1;
                        """,
                        (canonical_trip_id, canonical_trip_id, tenant_id),
                    )
                    attempt = await cur.fetchone()
                    await cur.execute(
                        "SELECT MAX(version_number) FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    v_row = await cur.fetchone()
                    version_num = v_row[0] if v_row and v_row[0] else 0
                    if not attempt and trip.get("status") in ("PLANNING", "EDITING"):
                        raise RuntimeError(
                            "Trip lifecycle is active but no durable workflow attempt exists"
                        )
                    if attempt:
                        return {
                            "trip_id": canonical_trip_id,
                            "status": trip.get("status", "PLANNING"),
                            "correlation_id": attempt[1],
                            "attempt_number": attempt[6],
                            "started_at": str(attempt[7]) if attempt[7] else None,
                            "deadline_at": str(attempt[8]) if attempt[8] else None,
                            "last_heartbeat_at": str(attempt[9])
                            if attempt[9]
                            else None,
                            "domains": attempt[5]
                            if isinstance(attempt[5], dict)
                            else {},
                            "cancellation_requested": trip.get("status") == "CANCELLED",
                            "last_error_code": attempt[10],
                            "current_version_number": version_num,
                            "events_url": f"/api/v1/trips/{attempt[1]}/stream",
                        }
    return {
        "trip_id": canonical_trip_id,
        "status": trip.get("status", "DRAFT"),
        "correlation_id": trip.get("correlation_id", canonical_trip_id),
        "attempt_number": 1,
        "domains": {},
        "cancellation_requested": trip.get("status") == "CANCELLED",
        "current_version_number": trip.get("lock_version", 1),
        "events_url": f"/api/v1/trips/{trip.get('correlation_id', canonical_trip_id)}/stream",
    }


async def db_archive_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    """
    Archives a trip, recording its pre-archive status (Section 3.5).
    Enforces atomic transition, version snapshot, trip_events and outbox.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, archived_from_status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, current_status = row[0], row[1]
                    if current_status in ("PLANNING", "EDITING"):
                        raise ValueError(
                            f"Cannot archive trip while in state '{current_status}'"
                        )
                    res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=[
                            "DRAFT",
                            "PARTIAL",
                            "COMPLETED",
                            "FAILED",
                            "CANCELLED",
                        ],
                        new_status="ARCHIVED",
                        actor_user_id=user_id,
                        event_type="com.travelbrain.trip.archived.v1",
                        event_payload={
                            "action": "archive",
                            "archived_from_status": current_status,
                        },
                        archived_from_status=current_status,
                        conn=conn,
                        outbox_stream="stream:travel:trip:events",
                        outbox_event_type="com.travelbrain.trip.archived.v1",
                        version_summary=f"Archived trip from status {current_status}",
                        version_source_kind="archive",
                    )
                    return {
                        "trip_id": res["trip_id"],
                        "correlation_id": res["correlation_id"],
                        "status": res["status"],
                        "lock_version": res["lock_version"],
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            curr = t.get("status")
            if curr in ("PLANNING", "EDITING"):
                raise ValueError(f"Cannot archive trip while in state '{curr}'")
            res = await transition_trip(
                tenant_id=tenant_id,
                trip_id=t["trip_id"],
                expected_status=[
                    "DRAFT",
                    "PARTIAL",
                    "COMPLETED",
                    "FAILED",
                    "CANCELLED",
                ],
                new_status="ARCHIVED",
                actor_user_id=user_id,
                archived_from_status=curr,
            )
            return {
                "trip_id": res["trip_id"],
                "correlation_id": res["correlation_id"],
                "status": res["status"],
                "lock_version": res["lock_version"],
            }
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_restore_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    """
    Restores an archived trip to its prior status or DRAFT (Section 3.5).
    Enforces atomic transition, version snapshot, trip_events and outbox.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, archived_from_status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, curr_status, archived_from = row[0], row[1], row[2]
                    if curr_status != "ARCHIVED":
                        raise ValueError(
                            f"Trip is not archived (current status: '{curr_status}')"
                        )
                    restore_status = archived_from or "DRAFT"
                    if restore_status in ("PLANNING", "EDITING"):
                        restore_status = "PARTIAL"
                    res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status="ARCHIVED",
                        new_status=restore_status,
                        actor_user_id=user_id,
                        event_type="com.travelbrain.trip.restored.v1",
                        event_payload={
                            "action": "restore",
                            "restored_to_status": restore_status,
                        },
                        conn=conn,
                        outbox_stream="stream:travel:trip:events",
                        outbox_event_type="com.travelbrain.trip.restored.v1",
                        version_summary=f"Restored trip to status {restore_status}",
                        version_source_kind="restore",
                    )
                    return {
                        "trip_id": res["trip_id"],
                        "correlation_id": res["correlation_id"],
                        "status": res["status"],
                        "lock_version": res["lock_version"],
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            curr = t.get("status")
            if curr != "ARCHIVED":
                raise ValueError(f"Trip is not archived (current status: '{curr}')")
            restore_status = t.get("archived_from_status") or "DRAFT"
            if restore_status in ("PLANNING", "EDITING"):
                restore_status = "PARTIAL"
            res = await transition_trip(
                tenant_id=tenant_id,
                trip_id=t["trip_id"],
                expected_status="ARCHIVED",
                new_status=restore_status,
                actor_user_id=user_id,
            )
            return {
                "trip_id": res["trip_id"],
                "correlation_id": res["correlation_id"],
                "status": res["status"],
                "lock_version": res["lock_version"],
            }
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_duplicate_trip(
    tenant_id: str, trip_id: str, user_id: str
) -> dict[str, Any]:
    """
    Deep clones a trip as a new DRAFT within a single transaction (Section 3.5).
    Clones metadata, itinerary items, budget entries, creates version 1 snapshot, writes event and outbox.
    """
    source_trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not source_trip:
        raise KeyError(f"Trip '{trip_id}' not found")
    new_cid = f"cid_{uuid.uuid4().hex[:12]}"
    new_trip_id = f"trip_{new_cid}"
    new_title = f"{source_trip.get('title', 'Trip')} (Copy)"
    source_canonical_id = source_trip.get("trip_id") or trip_id
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_dict = {
        "source_trip_id": source_canonical_id,
        **(source_trip.get("metadata") or {}),
    }
    meta_json = json.dumps(meta_dict)
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            new_trip_id,
                            tenant_id,
                            user_id,
                            new_cid,
                            None,
                            source_trip.get("user_query", ""),
                            new_title,
                            source_trip.get("destination"),
                            source_trip.get("departure_city"),
                            source_trip.get("start_date"),
                            source_trip.get("end_date"),
                            source_trip.get("currency", "USD"),
                            meta_json,
                        ),
                    )
                    row = await cur.fetchone()
                    # Copy itinerary items
                    await cur.execute(
                        """
                        INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at)
                        SELECT f'item_' || md5(random()::text || clock_timestamp()::text), %s, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, NOW(), NOW()
                        FROM itinerary_items
                        WHERE trip_id = %s AND tenant_id = %s;
                        """,
                        (new_trip_id, source_canonical_id, tenant_id),
                    )
                    # Copy budget entries
                    await cur.execute(
                        """
                        INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                        SELECT f'bud_' || md5(random()::text || clock_timestamp()::text), %s, tenant_id, category, allocated_amount, actual_amount, currency, notes, NOW(), NOW()
                        FROM budget_entries
                        WHERE trip_id = %s AND tenant_id = %s;
                        """,
                        (new_trip_id, source_canonical_id, tenant_id),
                    )
                    # Create Version 1 Snapshot
                    await db_create_trip_version(
                        tenant_id,
                        new_trip_id,
                        user_id,
                        f"Duplicated from trip {source_canonical_id}",
                        conn=conn,
                        source_kind="duplicate",
                    )
                    # Write trip event & outbox
                    payload_dict = {
                        "trip_id": new_trip_id,
                        "source_trip_id": source_canonical_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": new_cid,
                        "title": new_title,
                        "status": "DRAFT",
                        "created_at": str(row[6]),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": new_cid,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            new_cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            new_cid,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.created.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    return {
                        "trip_id": new_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": new_cid,
                        "title": new_title,
                        "status": "DRAFT",
                        "lock_version": 1,
                        "created_at": str(row[6]),
                        "updated_at": str(row[7]),
                    }
    # In-memory fallback
    t_dict = {
        "trip_id": new_trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": new_cid,
        "active_correlation_id": None,
        "title": new_title,
        "user_query": source_trip.get("user_query", ""),
        "destination": source_trip.get("destination"),
        "departure_city": source_trip.get("departure_city"),
        "start_date": source_trip.get("start_date"),
        "end_date": source_trip.get("end_date"),
        "currency": source_trip.get("currency", "USD"),
        "metadata": meta_dict,
        "status": "DRAFT",
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][new_trip_id] = t_dict
    return t_dict


async def db_update_trip_metadata(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    patch_dict: dict[str, Any],
    expected_lock_version: int | None = None,
) -> dict[str, Any]:
    """
    Updates trip metadata with lock_version validation, version snapshot,
    trip_event, and outbox record within a single transaction (Section 3.5).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, lock_version, status, deleted_at FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, current_lock = row[0], row[1]
                    if row[3] is not None:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    if row[2] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{row[2]}'"
                        )
                    expected_lock = (
                        expected_lock_version
                        if expected_lock_version is not None
                        else patch_dict.get("expected_lock_version")
                    )
                    if expected_lock is not None and expected_lock != current_lock:
                        raise ValueError(
                            f"Lock version conflict: expected {expected_lock}, current is {current_lock}"
                        )
                    updates, vals = [], []
                    if "title" in patch_dict and patch_dict["title"] is not None:
                        updates.append("title = %s")
                        vals.append(patch_dict["title"])
                    if "destination" in patch_dict:
                        updates.append("destination = %s")
                        vals.append(patch_dict["destination"])
                    if "departure_city" in patch_dict:
                        updates.append("departure_city = %s")
                        vals.append(patch_dict["departure_city"])
                    if "start_date" in patch_dict:
                        updates.append("start_date = %s")
                        vals.append(patch_dict["start_date"])
                    if "end_date" in patch_dict:
                        updates.append("end_date = %s")
                        vals.append(patch_dict["end_date"])
                    if "currency" in patch_dict and patch_dict["currency"] is not None:
                        updates.append("currency = %s")
                        vals.append(patch_dict["currency"])
                    if "metadata" in patch_dict and patch_dict["metadata"] is not None:
                        updates.append("metadata = %s::jsonb")
                        vals.append(json.dumps(patch_dict["metadata"]))
                    if updates:
                        updates.append("updated_at = NOW()")
                        updates.append("lock_version = lock_version + 1")
                        sql = f"UPDATE trips SET {', '.join(updates)} WHERE trip_id = %s AND tenant_id = %s RETURNING trip_id;"
                        vals.extend([real_trip_id, tenant_id])
                        await cur.execute(sql, tuple(vals))
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        "Updated trip metadata",
                        conn=conn,
                        source_kind="manual_edit",
                    )
                    # Write trip event and outbox entry
                    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "patch_dict": patch_dict,
                        "updated_at": datetime.now(UTC).isoformat(),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.updated.v1",
                        "subject": real_trip_id,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            real_trip_id,
                            "com.travelbrain.trip.updated.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.updated.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    res_trip = await get_trip_by_id(real_trip_id, tenant_id=tenant_id)
                    if res_trip is None:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    return res_trip
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_soft_delete_trip(tenant_id: str, trip_id: str, user_id: str) -> bool:
    """Soft-delete a trip with an atomic lifecycle audit and outbox record."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE trips SET deleted_at = NOW(), deleted_by = %s, updated_by = %s, updated_at = NOW(), lock_version = lock_version + 1 WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL AND status NOT IN ('PLANNING', 'EDITING') RETURNING trip_id, correlation_id, status;",
                        (user_id, user_id, trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    real_trip_id, cid, prior_status = row
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"Soft-deleted trip from status {prior_status}",
                        conn=conn,
                        source_kind="soft_delete",
                    )
                    event_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "actor_user_id": user_id,
                        "status": "DELETED",
                        "previous_status": prior_status,
                    }
                    await cur.execute(
                        "INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            event_id,
                            tenant_id,
                            cid or real_trip_id,
                            "com.travelbrain.trip.deleted.v1",
                            json.dumps(payload),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            cid or real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.deleted.v1",
                            json.dumps(
                                {
                                    "specversion": "1.0",
                                    "id": event_id,
                                    "source": "/services/bff-gateway",
                                    "type": "com.travelbrain.trip.deleted.v1",
                                    "subject": cid or real_trip_id,
                                    "datacontenttype": "application/json",
                                    "data": payload,
                                }
                            ),
                        ),
                    )
                    return True
    for trip in _in_memory_db.get("trips", {}).values():
        if trip.get("tenant_id") == tenant_id and (
            trip.get("trip_id") == trip_id or trip.get("correlation_id") == trip_id
        ):
            if trip.get("deleted_at") is not None or trip.get("status") in (
                "PLANNING",
                "EDITING",
            ):
                return False
            trip["deleted_at"] = datetime.now(UTC).isoformat()
            trip["deleted_by"] = user_id
            trip["lock_version"] = trip.get("lock_version", 0) + 1
            return True
    return False


async def db_restore_trip_version(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    version_number: int,
    expected_lock_version: int | None = None,
    change_summary: str | None = None,
) -> dict[str, Any]:
    """
    Atomically rolls back a trip to a historical version snapshot by creating a NEW version snapshot for the rollback (Section 5.6).
    Rejects if trip is in PLANNING or EDITING state.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # 1. Lock trip row
                    await cur.execute(
                        "SELECT trip_id, user_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, _owner_id, current_status, current_lock = (
                        t_row[0],
                        t_row[1],
                        t_row[2],
                        t_row[3],
                    )
                    # 2. Reject if active workflow state (PLANNING or EDITING)
                    if current_status in ("PLANNING", "EDITING"):
                        raise TripStateConflictError(
                            f"Cannot restore trip version while trip is in active state '{current_status}'"
                        )
                    # 3. Check optimistic concurrency lock version if provided
                    if (
                        expected_lock_version is not None
                        and expected_lock_version != current_lock
                    ):
                        raise ValueError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {current_lock}"
                        )
                    # 4. Load immutable target snapshot_payload
                    await cur.execute(
                        "SELECT snapshot_payload FROM trip_versions WHERE trip_id = %s AND tenant_id = %s AND version_number = %s;",
                        (real_trip_id, tenant_id, version_number),
                    )
                    v_row = await cur.fetchone()
                    if not v_row:
                        raise KeyError(
                            f"Version {version_number} not found for trip '{trip_id}'"
                        )
                    snap = (
                        v_row[0] if isinstance(v_row[0], dict) else json.loads(v_row[0])
                    )
                    # 5. Extract snapshot objects and normalize status
                    snap_trip = snap.get("trip", {})
                    snap_items = snap.get("itinerary_items", [])
                    snap_budgets = snap.get("budget_entries", [])
                    snap_prov = snap.get("provider_provenance", [])
                    target_status = snap_trip.get("status", "COMPLETED")
                    if target_status in ("PLANNING", "EDITING"):
                        target_status = "DRAFT"
                    # 6. Restore trip metadata
                    await cur.execute(
                        """
                        UPDATE trips
                        SET title = %s,
                            destination = %s,
                            departure_city = %s,
                            start_date = %s,
                            end_date = %s,
                            currency = %s,
                            user_query = %s,
                            flight_results = %s,
                            hotel_results = %s,
                            weather_results = %s,
                            itinerary = %s,
                            final_response = %s,
                            status = %s,
                            active_correlation_id = NULL,
                            planning_started_at = NULL,
                            planning_completed_at = CASE WHEN %s IN ('COMPLETED', 'PARTIAL') THEN NOW() ELSE NULL END,
                            cancelled_at = CASE WHEN %s = 'CANCELLED' THEN NOW() ELSE NULL END,
                            last_failed_at = CASE WHEN %s = 'FAILED' THEN NOW() ELSE NULL END,
                            archived_at = CASE WHEN %s = 'ARCHIVED' THEN COALESCE(archived_at, NOW()) ELSE NULL END,
                            metadata = %s::jsonb,
                            updated_by = %s,
                            updated_at = NOW(),
                            lock_version = lock_version + 1
                        WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;
                        """,
                        (
                            snap_trip.get("title"),
                            snap_trip.get("destination"),
                            snap_trip.get("departure_city"),
                            snap_trip.get("start_date"),
                            snap_trip.get("end_date"),
                            snap_trip.get("currency", "USD"),
                            snap_trip.get("user_query", ""),
                            snap_trip.get("flight_results", ""),
                            snap_trip.get("hotel_results", ""),
                            snap_trip.get("weather_results", ""),
                            snap_trip.get("itinerary", ""),
                            snap_trip.get("final_response", ""),
                            target_status,
                            target_status,
                            target_status,
                            target_status,
                            target_status,
                            json.dumps(snap_trip.get("metadata", {})),
                            user_id,
                            real_trip_id,
                            tenant_id,
                        ),
                    )
                    # 7. Reinsert itinerary_items
                    await cur.execute(
                        "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for item in snap_items:
                        item_id = item.get("item_id") or f"item_{uuid.uuid4().hex[:12]}"
                        meta = item.get("metadata") or {}
                        if isinstance(meta, dict) and "edit" not in meta:
                            meta["edit"] = {
                                "is_user_edited": True,
                                "edited_by": user_id,
                                "edited_at": datetime.now(UTC).isoformat(),
                                "edit_source": "version_restore",
                                "locked_from_regeneration": True,
                            }
                        await cur.execute(
                            """
                            INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW(), NOW());
                            """,
                            (
                                item_id,
                                real_trip_id,
                                tenant_id,
                                item.get("day_number", 1),
                                item.get("sort_order", 1),
                                item.get("title", "Untitled"),
                                item.get("description"),
                                item.get("category", "activity"),
                                item.get("start_time"),
                                item.get("end_time"),
                                item.get("location_name"),
                                item.get("latitude"),
                                item.get("longitude"),
                                item.get("estimated_cost", 0.0),
                                item.get("currency", "USD"),
                                item.get("booking_reference"),
                                json.dumps(meta),
                            ),
                        )
                    # 8. Reinsert budget_entries
                    await cur.execute(
                        "DELETE FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for b in snap_budgets:
                        entry_id = b.get("entry_id") or f"bud_{uuid.uuid4().hex[:12]}"
                        await cur.execute(
                            """
                            INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW());
                            """,
                            (
                                entry_id,
                                real_trip_id,
                                tenant_id,
                                b.get("category", "misc"),
                                b.get("allocated_amount", 0.0),
                                b.get("actual_amount", 0.0),
                                b.get("currency", "USD"),
                                b.get("notes"),
                            ),
                        )
                    # 9. Restore the exact provenance snapshot, including an empty snapshot.
                    await cur.execute(
                        "DELETE FROM provider_provenance WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for prov in snap_prov:
                        provenance_id = (
                            prov.get("provenance_id") or f"prov_{uuid.uuid4().hex[:12]}"
                        )
                        await cur.execute(
                            """
                                INSERT INTO provider_provenance (provenance_id, trip_id, tenant_id, provider_name, domain, fetch_status, latency_ms, raw_payload_hash, fetched_at)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW());
                                """,
                            (
                                provenance_id,
                                real_trip_id,
                                tenant_id,
                                prov.get("provider_name", "unknown"),
                                prov.get("domain", "general"),
                                prov.get("fetch_status", "live"),
                                prov.get("latency_ms", 0.0),
                                prov.get("raw_payload_hash"),
                            ),
                        )
                    # 10. Create NEW version snapshot representing the rollback with source.kind='version_restore'
                    summary_text = (
                        change_summary
                        or f"Restored snapshot from version {version_number}"
                    )
                    new_version = await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        summary_text,
                        conn=conn,
                        source_kind="version_restore",
                        base_version_number=version_number,
                    )
                    restore_event_id = f"evt_{uuid.uuid4().hex[:12]}"
                    restore_payload = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "restored_version": version_number,
                        "source": "version_restore",
                        "actor_user_id": user_id,
                        "status": target_status,
                    }
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.version_restored.v1",
                            json.dumps(
                                {
                                    "specversion": "1.0",
                                    "id": restore_event_id,
                                    "source": "/services/bff-gateway",
                                    "type": "com.travelbrain.trip.version_restored.v1",
                                    "subject": real_trip_id,
                                    "datacontenttype": "application/json",
                                    "data": restore_payload,
                                }
                            ),
                        ),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "restored_version": version_number,
                        "new_version": new_version,
                        "status": target_status,
                    }
    raise KeyError(f"Trip '{trip_id}' not found")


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


async def db_is_workflow_cancelled(
    tenant_id: str, correlation_id: str, replica: bool = False
) -> bool:
    """Checks if a trip or workflow attempt has been cancelled in PostgreSQL (Gap F / Section 6.5)."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=False) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT status FROM trips WHERE (correlation_id = %s OR active_correlation_id = %s OR trip_id = %s) AND tenant_id = %s;",
                        (correlation_id, correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if row and row[0] == "CANCELLED":
                        return True
                    await cur.execute(
                        "SELECT status FROM trip_workflow_attempts WHERE correlation_id = %s AND tenant_id = %s ORDER BY created_at DESC LIMIT 1;",
                        (correlation_id, tenant_id),
                    )
                    row2 = await cur.fetchone()
                    return bool(row2 and row2[0] == "CANCELLED")
    for trip in _in_memory_db.get("trips", {}).values():
        if (
            trip.get("tenant_id") == tenant_id
            and (
                trip.get("correlation_id") == correlation_id
                or trip.get("active_correlation_id") == correlation_id
                or trip.get("last_cancelled_correlation_id") == correlation_id
                or trip.get("trip_id") == correlation_id
            )
            and trip.get("status") == "CANCELLED"
        ):
            return True
    return False


workflow_is_cancelled = db_is_workflow_cancelled


async def db_is_workflow_current(
    tenant_id: str, trip_id: str, correlation_id: str, replica: bool = False
) -> bool:
    """Checks the durable primary workflow fence; missing/mismatched state is never current."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=False) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT status, active_correlation_id FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    status, active_cid = row[0], row[1]
                    if (
                        status not in ("PLANNING", "EDITING")
                        or active_cid != correlation_id
                    ):
                        return False
                    await cur.execute(
                        "SELECT status FROM trip_workflow_attempts WHERE correlation_id = %s AND trip_id = %s AND tenant_id = %s ORDER BY created_at DESC LIMIT 1;",
                        (correlation_id, trip_id, tenant_id),
                    )
                    attempt = await cur.fetchone()
                    return bool(attempt and attempt[0] in ("QUEUED", "RUNNING"))
    # The only permitted no-database path is explicitly enabled development fallback.
    for trip in _in_memory_db.get("trips", {}).values():
        if trip.get("tenant_id") == tenant_id and (
            trip.get("trip_id") == trip_id or trip.get("correlation_id") == trip_id
        ):
            return (
                trip.get("status") in ("PLANNING", "EDITING")
                and trip.get("active_correlation_id") == correlation_id
            )
    return False


workflow_is_current = db_is_workflow_current


async def db_get_workflow_attempt(
    tenant_id: str,
    correlation_id: str,
) -> dict[str, Any] | None:
    """Retrieves the latest workflow attempt record for a trip or correlation ID (Section 6.1)."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                               workflow_mode, status, requested_domains, domain_states, attempt_number,
                               started_at, deadline_at, completed_at, cancelled_at, last_heartbeat_at,
                               error_code, error_message, created_by, created_at, updated_at
                        FROM trip_workflow_attempts
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s
                        ORDER BY created_at DESC LIMIT 1;
                        """,
                        (correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if row:
                        req_doms = row[7]
                        if isinstance(req_doms, str):
                            try:
                                req_doms = json.loads(req_doms)
                            except (json.JSONDecodeError, TypeError):
                                req_doms = []
                        dom_states = row[8]
                        if isinstance(dom_states, str):
                            try:
                                dom_states = json.loads(dom_states)
                            except (json.JSONDecodeError, TypeError):
                                dom_states = {}
                        return {
                            "attempt_id": row[0],
                            "tenant_id": row[1],
                            "trip_id": row[2],
                            "correlation_id": row[3],
                            "idempotency_key": row[4],
                            "workflow_mode": row[5],
                            "status": row[6],
                            "requested_domains": req_doms or [],
                            "domain_states": dom_states or {},
                            "attempt_number": row[9] or 1,
                            "started_at": str(row[10]) if row[10] else None,
                            "deadline_at": str(row[11]) if row[11] else None,
                            "completed_at": str(row[12]) if row[12] else None,
                            "cancelled_at": str(row[13]) if row[13] else None,
                            "last_heartbeat_at": str(row[14]) if row[14] else None,
                            "error_code": row[15],
                            "error_message": row[16],
                            "created_by": row[17],
                            "created_at": str(row[18]) if row[18] else None,
                            "updated_at": str(row[19]) if row[19] else None,
                        }
                    return None
    # In-memory fallback
    for att in reversed(_in_memory_db.get("trip_workflow_attempts", [])):
        if (
            att.get("correlation_id") == correlation_id
            or att.get("trip_id") == correlation_id
        ) and att.get("tenant_id") == tenant_id:
            return att
    return None


async def db_update_domain_attempt_state(
    tenant_id: str,
    correlation_id: str,
    domain: str,
    status: str,
    attempt_count: int | None = None,
    error_code: str | None = None,
    retryable: bool = True,
) -> bool:
    """Updates domain_states JSONB payload in trip_workflow_attempts (Section 6.1)."""
    pool = await init_db_pool()
    now_iso = datetime.now(UTC).isoformat()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT domain_states FROM trip_workflow_attempts
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    dom_states: dict[str, Any] = {}
                    if row and row[0]:
                        dom_states = (
                            row[0] if isinstance(row[0], dict) else json.loads(row[0])
                        )
                    curr_d_state = dom_states.get(domain, {})
                    prev_count = (
                        curr_d_state.get("attempt_count", 0)
                        if isinstance(curr_d_state, dict)
                        else 0
                    )
                    eff_count = (
                        attempt_count
                        if attempt_count is not None
                        else (
                            prev_count + 1
                            if status in ("RUNNING", "QUEUED")
                            else max(prev_count, 1)
                        )
                    )
                    new_d_state = {
                        "status": status,
                        "attempt_count": eff_count,
                        "started_at": (
                            curr_d_state.get("started_at")
                            if isinstance(curr_d_state, dict)
                            else None
                        )
                        or (now_iso if status in ("RUNNING", "QUEUED") else None),
                        "completed_at": now_iso
                        if status in ("COMPLETED", "FAILED")
                        else (
                            curr_d_state.get("completed_at")
                            if isinstance(curr_d_state, dict)
                            else None
                        ),
                        "last_error_code": error_code
                        if error_code is not None
                        else (
                            curr_d_state.get("last_error_code")
                            if isinstance(curr_d_state, dict)
                            else None
                        ),
                        "retryable": retryable,
                        "updated_at": now_iso,
                    }
                    dom_states[domain] = new_d_state
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET domain_states = %s::jsonb,
                            last_heartbeat_at = NOW(),
                            updated_at = NOW()
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s;
                        """,
                        (
                            json.dumps(dom_states),
                            correlation_id,
                            correlation_id,
                            tenant_id,
                        ),
                    )
                    return True
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if (
            att.get("correlation_id") == correlation_id
            or att.get("trip_id") == correlation_id
        ) and att.get("tenant_id") == tenant_id:
            dom_states = att.get("domain_states", {})
            curr_d = dom_states.get(domain, {})
            prev_cnt = curr_d.get("attempt_count", 0) if isinstance(curr_d, dict) else 0
            eff_cnt = (
                attempt_count
                if attempt_count is not None
                else (
                    prev_cnt + 1
                    if status in ("RUNNING", "QUEUED")
                    else max(prev_cnt, 1)
                )
            )
            dom_states[domain] = {
                "status": status,
                "attempt_count": eff_cnt,
                "started_at": (
                    curr_d.get("started_at") if isinstance(curr_d, dict) else None
                )
                or (now_iso if status in ("RUNNING", "QUEUED") else None),
                "completed_at": now_iso
                if status in ("COMPLETED", "FAILED")
                else (curr_d.get("completed_at") if isinstance(curr_d, dict) else None),
                "last_error_code": error_code
                if error_code is not None
                else (
                    curr_d.get("last_error_code") if isinstance(curr_d, dict) else None
                ),
                "retryable": retryable,
                "updated_at": now_iso,
            }
            att["domain_states"] = dom_states
            att["last_heartbeat_at"] = now_iso
            return True
    return False


ALLOWED_TRIP_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"PLANNING", "CANCELLED", "ARCHIVED"},
    "PLANNING": {"PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
    "PARTIAL": {"PLANNING", "EDITING", "ARCHIVED"},
    "COMPLETED": {"EDITING", "PLANNING", "ARCHIVED"},
    "EDITING": {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"},
    "FAILED": {"PLANNING", "EDITING", "ARCHIVED"},
    "CANCELLED": {"PLANNING", "ARCHIVED"},
    "ARCHIVED": {"DRAFT", "PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
}


async def db_get_trip_detail(
    trip_id: str, tenant_id: str, replica: bool = False
) -> dict[str, Any]:
    """
    Hydrates full trip details including itinerary_items, budget_entries,
    collaborators, provider_provenance, and current_version_number.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id, replica=replica)
    if not trip:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    canonical_trip_id = trip.get("trip_id") or trip_id
    items = []
    budgets = []
    collaborators = []
    provenance = []
    current_version = 0
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    # 1. Itinerary items
                    await cur.execute(
                        """
                        SELECT item_id, day_number, title, description, category, start_time, end_time,
                               location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, sort_order
                        FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s ORDER BY day_number ASC, sort_order ASC;
                        """,
                        (canonical_trip_id, tenant_id),
                    )
                    i_rows = await cur.fetchall()
                    for r in i_rows:
                        items.append(
                            {
                                "item_id": r[0],
                                "day_number": r[1],
                                "title": r[2],
                                "description": r[3],
                                "category": r[4],
                                "start_time": str(r[5]) if r[5] else None,
                                "end_time": str(r[6]) if r[6] else None,
                                "location_name": r[7],
                                "latitude": r[8],
                                "longitude": r[9],
                                "estimated_cost": float(r[10])
                                if r[10] is not None
                                else 0.0,
                                "currency": r[11] or "USD",
                                "booking_reference": r[12],
                                "metadata": r[13]
                                if isinstance(r[13], dict)
                                else (json.loads(r[13]) if r[13] else {}),
                                "sort_order": r[14],
                            }
                        )
                    # 2. Budget entries
                    await cur.execute(
                        "SELECT entry_id, category, allocated_amount, actual_amount, currency, notes FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    b_rows = await cur.fetchall()
                    for r in b_rows:
                        budgets.append(
                            {
                                "entry_id": r[0],
                                "category": r[1],
                                "allocated_amount": float(r[2])
                                if r[2] is not None
                                else 0.0,
                                "actual_amount": float(r[3])
                                if r[3] is not None
                                else 0.0,
                                "currency": r[4] or "USD",
                                "notes": r[5],
                            }
                        )
                    # 3. Collaborators
                    await cur.execute(
                        "SELECT user_id, role, created_at FROM trip_collaborators WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    c_rows = await cur.fetchall()
                    for r in c_rows:
                        collaborators.append(
                            {
                                "user_id": r[0],
                                "role": r[1],
                                "created_at": str(r[2]) if r[2] else None,
                            }
                        )
                    # 4. Provider provenance
                    await cur.execute(
                        "SELECT provenance_id, provider_name, domain, fetch_status, latency_ms, fetched_at FROM provider_provenance WHERE trip_id = %s AND tenant_id = %s ORDER BY fetched_at DESC;",
                        (canonical_trip_id, tenant_id),
                    )
                    p_rows = await cur.fetchall()
                    for r in p_rows:
                        provenance.append(
                            {
                                "provenance_id": r[0],
                                "provider_name": r[1],
                                "domain": r[2],
                                "fetch_status": r[3],
                                "latency_ms": r[4],
                                "fetched_at": str(r[5]) if r[5] else None,
                            }
                        )
                    # 5. Version number
                    await cur.execute(
                        "SELECT COALESCE(MAX(version_number), 0) FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    v_row = await cur.fetchone()
                    if v_row:
                        current_version = v_row[0] or 0
    detail = {
        **trip,
        "id": trip.get("trip_id") or trip_id,
        "query": trip.get("user_query") or "",
        "itinerary_items": items,
        "budget_entries": budgets,
        "collaborators": collaborators,
        "provider_provenance": provenance,
        "providers_degraded": {
            "flight": trip.get("flight_degraded", False),
            "hotel": trip.get("hotel_degraded", False),
            "weather": trip.get("weather_degraded", False),
        },
        "current_version_number": current_version,
    }
    return detail


async def db_retry_trip_planning(
    tenant_id: str,
    user_id: str,
    trip_id: str,
    domains: list[str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Retries failed or degraded domains by checking attempt budget and starting a new execution correlation (Section 6.3)."""
    settings = get_settings().workflow
    max_domain_attempts = settings.max_domain_attempts
    latest_attempt = await db_get_workflow_attempt(tenant_id, trip_id)
    target_domains = domains or []
    if not target_domains and latest_attempt:
        dom_states = latest_attempt.get("domain_states", {})
        req_doms = latest_attempt.get(
            "requested_domains", ["flight", "hotel", "weather", "synthesis"]
        )
        for d in req_doms:
            if d != "synthesis":
                d_st = dom_states.get(d, {})
                if (
                    d_st.get("status") != "COMPLETED"
                    and d_st.get("attempt_count", 0) < max_domain_attempts
                ):
                    target_domains.append(d)
    if not target_domains:
        target_domains = ["flight", "hotel", "weather", "synthesis"]
    new_cid = f"cid_{uuid.uuid4().hex[:12]}"
    idem_key = idempotency_key or f"retry_{uuid.uuid4().hex[:12]}"
    res = await db_start_trip_planning(
        tenant_id=tenant_id,
        user_id=user_id,
        trip_id=trip_id,
        correlation_id=new_cid,
        idempotency_key=idem_key,
        mode="full",
        user_query=f"Retry domains: {', '.join(target_domains)}",
        requested_domains=target_domains,
    )
    return res


async def db_get_version_diff(
    tenant_id: str,
    trip_id: str,
    version_number: int,
    against: str = "current",
    replica: bool = True,
) -> dict[str, Any]:
    """
    Calculates structured diff between a historical version snapshot and current state or another version (Section 5.5).
    """
    versions = await db_get_trip_versions(
        tenant_id=tenant_id, trip_id=trip_id, replica=replica
    )
    target_ver = next(
        (v for v in versions if v.get("version_number") == version_number), None
    )
    if not target_ver:
        raise NotFoundError(f"Version {version_number} not found for trip '{trip_id}'")
    target_snap = target_ver.get("snapshot_payload") or {}
    target_trip = target_snap.get("trip", {})
    target_items = target_snap.get("itinerary_items", [])
    target_budgets = target_snap.get("budget_entries", [])
    if against == "current":
        current_detail = await db_get_trip_detail(
            trip_id, tenant_id=tenant_id, replica=replica
        )
        against_snap = {
            "trip": {
                "title": current_detail.get("title"),
                "destination": current_detail.get("destination"),
                "departure_city": current_detail.get("departure_city"),
                "start_date": str(current_detail.get("start_date"))
                if current_detail.get("start_date")
                else None,
                "end_date": str(current_detail.get("end_date"))
                if current_detail.get("end_date")
                else None,
                "currency": current_detail.get("currency", "USD"),
                "status": current_detail.get("status"),
            },
            "itinerary_items": current_detail.get("itinerary_items", []),
            "budget_entries": current_detail.get("budget_entries", []),
        }
        from_version = current_detail.get("current_version_number", 0)
        to_version = version_number
    else:
        try:
            against_num = int(against)
        except ValueError:
            against_num = version_number - 1
        against_ver = next(
            (v for v in versions if v.get("version_number") == against_num), None
        )
        against_snap = (
            (against_ver.get("snapshot_payload") or {}) if against_ver else {}
        )
        from_version = against_num
        to_version = version_number
    against_trip = against_snap.get("trip", {})
    against_items = against_snap.get("itinerary_items", [])
    against_budgets = against_snap.get("budget_entries", [])
    # 1. Metadata diffs
    meta_diff_list = []
    meta_diff_dict = {}
    meta_keys = [
        "title",
        "destination",
        "departure_city",
        "start_date",
        "end_date",
        "currency",
        "status",
    ]
    for k in meta_keys:
        before_val = against_trip.get(k)
        after_val = target_trip.get(k)
        if before_val != after_val:
            meta_diff_list.append({"path": k, "before": before_val, "after": after_val})
            meta_diff_dict[k] = {"before": before_val, "after": after_val}
    # 2. Itinerary item diffs
    target_item_ids = {
        item.get("item_id"): item
        for item in target_items
        if isinstance(item, dict) and item.get("item_id")
    }
    against_item_ids = {
        item.get("item_id"): item
        for item in against_items
        if isinstance(item, dict) and item.get("item_id")
    }
    added_items = [
        item for iid, item in target_item_ids.items() if iid not in against_item_ids
    ]
    removed_items = [
        item for iid, item in against_item_ids.items() if iid not in target_item_ids
    ]
    modified_items = []
    updated_items = []
    moved_items = []
    reordered_items = []
    for iid, t_item in target_item_ids.items():
        if iid in against_item_ids:
            a_item = against_item_ids[iid]
            if t_item != a_item:
                diff_entry = {"before": a_item, "after": t_item}
                modified_items.append(diff_entry)
                updated_items.append(diff_entry)
                if a_item.get("day_number") != t_item.get("day_number"):
                    moved_items.append(
                        {
                            "item_id": iid,
                            "from_day": a_item.get("day_number"),
                            "to_day": t_item.get("day_number"),
                        }
                    )
                elif a_item.get("sort_order") != t_item.get("sort_order"):
                    reordered_items.append(
                        {
                            "item_id": iid,
                            "day_number": t_item.get("day_number"),
                            "from_sort": a_item.get("sort_order"),
                            "to_sort": t_item.get("sort_order"),
                        }
                    )
    # 3. Budget entry diffs
    target_budget_map = {
        b.get("category"): b
        for b in target_budgets
        if isinstance(b, dict) and b.get("category")
    }
    against_budget_map = {
        b.get("category"): b
        for b in against_budgets
        if isinstance(b, dict) and b.get("category")
    }
    added_budgets = [
        b for cat, b in target_budget_map.items() if cat not in against_budget_map
    ]
    removed_budgets = [
        b for cat, b in against_budget_map.items() if cat not in target_budget_map
    ]
    updated_budgets = []
    for cat, t_b in target_budget_map.items():
        if cat in against_budget_map:
            a_b = against_budget_map[cat]
            if t_b != a_b:
                updated_budgets.append({"before": a_b, "after": t_b})
    return {
        "trip_id": trip_id,
        "version_number": version_number,
        "against_version": str(against),
        "from_version": from_version,
        "to_version": to_version,
        "changes": {
            "metadata": meta_diff_list,
            "itinerary_items": {
                "added": added_items,
                "removed": removed_items,
                "updated": updated_items,
                "moved": moved_items,
                "reordered": reordered_items,
            },
            "budget_entries": {
                "added": added_budgets,
                "removed": removed_budgets,
                "updated": updated_budgets,
            },
        },
        "added_items": added_items,
        "removed_items": removed_items,
        "modified_items": modified_items,
        "metadata_changes": meta_diff_dict,
    }


async def db_create_and_start_trip_plan(
    tenant_id: str,
    user_id: str,
    title: str,
    user_query: str = "",
    destination: str | None = None,
    departure_city: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
    currency: str = "USD",
    metadata: dict[str, Any] | None = None,
    mode: str = "full",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """
    Atomically creates a DRAFT trip row, creates version-1 snapshot,
    transitions status to PLANNING, inserts a workflow attempt record,
    writes trip_events, and writes outbox records—all within a single
    PostgreSQL transaction (Finding F-05).
    Checks idempotency gate on (tenant_id, idempotency_key) to guarantee deduplication.
    """
    idem_key = idempotency_key or f"plan_{uuid.uuid4().hex[:16]}"
    cid = f"cid_{uuid.uuid4().hex[:12]}"
    trip_id = f"trip_{cid}"
    att_id = f"att_{uuid.uuid4().hex[:12]}"
    evt_draft_id = f"evt_{uuid.uuid4().hex[:12]}"
    evt_init_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_json = json.dumps(metadata or {})
    s_date = str(start_date) if start_date else None
    e_date = str(end_date) if end_date else None
    dates_str = f"{s_date} to {e_date}" if s_date and e_date else None
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # Serialize requests sharing a tenant-scoped idempotency key.
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));",
                        (f"{tenant_id}:{idem_key}",),
                    )
                    # 1. Idempotency Gate (Finding F-03 & F-11)
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    # 2. User profile
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    # 3. Create trip row directly in PLANNING state
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, planning_attempt_count, planning_started_at, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'PLANNING', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            trip_id,
                            tenant_id,
                            user_id,
                            cid,
                            cid,
                            user_query,
                            title,
                            destination,
                            departure_city,
                            s_date,
                            e_date,
                            currency,
                            meta_json,
                        ),
                    )
                    await cur.fetchone()
                    # 4. Version 1 snapshot
                    await db_create_trip_version(
                        tenant_id,
                        trip_id,
                        user_id,
                        "Initial Draft & Workflow Start",
                        conn=conn,
                        source_kind="initial_draft",
                    )
                    # 5. Workflow attempt
                    await cur.execute(
                        """
                        INSERT INTO trip_workflow_attempts (
                            attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                            workflow_mode, status, requested_domains, attempt_number,
                            started_at, deadline_at, created_by, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'RUNNING', %s::jsonb, 1, NOW(), NOW() + INTERVAL '300 seconds', %s, NOW(), NOW())
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                        """,
                        (
                            att_id,
                            tenant_id,
                            trip_id,
                            cid,
                            idem_key,
                            mode,
                            json.dumps(["flight", "hotel", "weather", "synthesis"]),
                            user_id,
                        ),
                    )
                    # 6. Draft created event & outbox
                    draft_payload = {
                        "trip_id": trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": cid,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "status": "PLANNING",
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    ce_draft_payload = {
                        "specversion": "1.0",
                        "id": evt_draft_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": draft_payload,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_draft_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(draft_payload),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            cid,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.created.v1",
                            json.dumps(ce_draft_payload),
                        ),
                    )
                    # 7. Planning initiated event & outbox
                    init_payload = {
                        "trip_id": trip_id,
                        "correlation_id": cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "user_query": user_query,
                        "attempt_id": att_id,
                        "planning_attempt_count": 1,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "dates": dates_str,
                        "workflow_mode": mode,
                        "target_day": None,
                        "target_section": None,
                        "requested_domains": [
                            "flight",
                            "hotel",
                            "weather",
                            "synthesis",
                        ],
                        "preserve_user_edits": True,
                        "expected_version_number": 1,
                        "idempotency_key": idem_key,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    ce_init_payload = {
                        "specversion": "1.0",
                        "id": evt_init_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.planning_initiated.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": init_payload,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_init_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.planning_initiated.v1",
                            json.dumps(init_payload),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            cid,
                            "stream:travel:planning:initiated",
                            "com.travelbrain.trip.planning_initiated.v1",
                            json.dumps(ce_init_payload),
                        ),
                    )
                    return {
                        "trip_id": trip_id,
                        "correlation_id": cid,
                        "status": "PLANNING",
                        "attempt_id": att_id,
                        "idempotency_key": idem_key,
                        "planning_attempt_count": 1,
                        "lock_version": 1,
                    }
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if att.get("tenant_id") == tenant_id and att.get("idempotency_key") == idem_key:
            return {
                "trip_id": att["trip_id"],
                "correlation_id": att["correlation_id"],
                "status": "PLANNING",
                "attempt_id": att["attempt_id"],
                "idempotency_key": idem_key,
                "planning_attempt_count": att.get("attempt_number", 1),
                "lock_version": 1,
            }
    t_dict = {
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": cid,
        "active_correlation_id": cid,
        "title": title,
        "user_query": user_query,
        "destination": destination,
        "departure_city": departure_city,
        "start_date": s_date,
        "end_date": e_date,
        "currency": currency,
        "metadata": metadata or {},
        "status": "PLANNING",
        "planning_attempt_count": 1,
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][trip_id] = t_dict
    att_dict = {
        "attempt_id": att_id,
        "tenant_id": tenant_id,
        "trip_id": trip_id,
        "correlation_id": cid,
        "idempotency_key": idem_key,
        "workflow_mode": mode,
        "status": "RUNNING",
        "attempt_number": 1,
    }
    if "trip_workflow_attempts" not in _in_memory_db:
        _in_memory_db["trip_workflow_attempts"] = []
    _in_memory_db["trip_workflow_attempts"].append(att_dict)
    return {
        "trip_id": trip_id,
        "correlation_id": cid,
        "status": "PLANNING",
        "attempt_id": att_id,
        "idempotency_key": idem_key,
        "planning_attempt_count": 1,
        "lock_version": 1,
    }
