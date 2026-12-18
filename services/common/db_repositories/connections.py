from contextlib import asynccontextmanager

"""
Postgres Database connection pool management, tenant RLS context setting,
and transactional operations for trips, append-only event audit, LLM usage ledger, outbox,
and Phase 2 identity schema persistence.
"""
import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import AsyncGenerator
from typing import Any

from services.core.config import get_settings
from services.shared.exceptions import (
    ServiceUnavailableError,
)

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
    env = os.getenv(
        "APP_ENV", os.getenv("APP_ENVIRONMENT", app_cfg.environment)
    ).lower()
    in_test_runner = "pytest" in sys.modules or "unittest" in sys.modules
    pool_cfg = db_cfg.get_service_pool_config(effective_svc)
    allow_fallback = (
        env in ("testing", "test")
        or in_test_runner
        or (env == "development" and db_cfg.allow_dev_fallback)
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
            if allow_fallback:
                logger.warning(
                    "PostgreSQL pool acquisition timed out in fallback mode; returning None."
                )
                return None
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
        if allow_fallback:
            return None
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


@asynccontextmanager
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
    env = os.getenv(
        "APP_ENV", os.getenv("APP_ENVIRONMENT", get_settings().app.environment)
    ).lower()
    in_test_runner = "pytest" in sys.modules or "unittest" in sys.modules
    allow_fallback = (
        env in ("testing", "test")
        or in_test_runner
        or (env == "development" and db_cfg.allow_dev_fallback)
    )
    try:
        pool = await init_db_pool(service_name=service_name, replica=use_replica)
    except _DB_ERRORS_WITH_TIMEOUT as exc:
        if use_replica and db_cfg.replica_fallback_to_primary:
            logger.warning(f"Replica pool failed ({exc}); falling back to primary.")
            try:
                pool = await init_db_pool(service_name=service_name, replica=False)
            except _DB_ERRORS_WITH_TIMEOUT as primary_exc:
                if allow_fallback:
                    pool = None
                else:
                    raise ServiceUnavailableError(
                        f"Database unavailable: {primary_exc}"
                    ) from primary_exc
        else:
            if allow_fallback:
                pool = None
            else:
                logger.warning(f"Database Unavailable: {exc}")
                raise ServiceUnavailableError(f"Database unavailable: {exc}") from exc
    if pool is None:
        if not allow_fallback:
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


@asynccontextmanager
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


@asynccontextmanager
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
