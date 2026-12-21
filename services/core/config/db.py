"""
Database Domain Settings.
"""

import os
from typing import Any
from urllib.parse import quote_plus

from pydantic import Field, model_validator

from services.core.config.base import BaseDomainSettings

SERVICE_POOL_PROFILES: dict[str, tuple[int, int, float, float]] = {
    "bff_gateway": (5, 20, 5.0, 10.0),
    "bff-gateway": (5, 20, 5.0, 10.0),
    "auth_service": (5, 25, 3.0, 5.0),
    "auth-service": (5, 25, 3.0, 5.0),
    "trip_store": (2, 10, 10.0, 30.0),
    "trip-store": (2, 10, 10.0, 30.0),
    "synthesis_service": (2, 10, 5.0, 15.0),
    "synthesis-service": (2, 10, 5.0, 15.0),
    "flight_service": (2, 10, 5.0, 15.0),
    "flight-service": (2, 10, 5.0, 15.0),
    "hotel_service": (2, 10, 5.0, 15.0),
    "hotel-service": (2, 10, 5.0, 15.0),
    "weather_service": (2, 10, 5.0, 15.0),
    "weather-service": (2, 10, 5.0, 15.0),
}


class DatabaseSettings(BaseDomainSettings):
    # Primary PostgreSQL Settings
    host: str = Field(default="localhost", description="PostgreSQL host")
    port: int = Field(default=5432, description="PostgreSQL port")
    db_name: str = Field(default="travelbrain", description="PostgreSQL database name")
    user: str = Field(default="travelbrain", description="PostgreSQL user")
    password: str = Field(default="", description="PostgreSQL password")
    admin_user: str | None = Field(
        default=None,
        description="Dedicated BYPASSRLS admin/maintenance PostgreSQL user",
    )
    admin_password: str | None = Field(
        default=None,
        description="Dedicated BYPASSRLS admin/maintenance PostgreSQL password",
    )
    migration_user: str | None = Field(
        default=None, description="PostgreSQL owner/migration user"
    )
    # Connection Pool Settings
    pool_min_size: int = Field(default=2, ge=1, description="Minimum pool size")
    pool_max_size: int = Field(default=10, ge=1, description="Maximum pool size")
    pool_timeout_seconds: float = Field(
        default=5.0, gt=0, description="Connection acquire timeout in seconds"
    )
    statement_timeout_seconds: float = Field(
        default=10.0, gt=0, description="Statement timeout in seconds"
    )
    statement_timeout_ms: int = Field(
        default=10000, gt=0, description="Statement timeout in milliseconds"
    )
    ssl_mode: str = Field(default="prefer", description="SSL mode")
    # Fail-Closed / Dev Fallback Settings
    allow_dev_fallback: bool = Field(
        default=False,
        description="Allow controlled in-memory fallback in development profile only",
    )
    # Read Replica Routing Settings
    read_replica_host: str | None = Field(
        default=None, description="PostgreSQL read replica host"
    )
    read_replica_port: int = Field(
        default=5432, description="PostgreSQL read replica port"
    )
    replica_enabled: bool = Field(
        default=True, description="Enable read replica query routing"
    )
    replica_fallback_to_primary: bool = Field(
        default=True,
        description="Explicitly fall back to primary pool if read replica is unavailable",
    )
    replica_max_lag_seconds: float = Field(
        default=10.0, description="Maximum acceptable replication lag in seconds"
    )
    # PgBouncer Transaction Pooler Settings
    pgbouncer_host: str | None = Field(
        default=None, description="PgBouncer connection pooler host"
    )
    pgbouncer_port: int = Field(
        default=6432, description="PgBouncer connection pooler port"
    )
    use_pgbouncer: bool = Field(
        default=False, description="Enable routing through PgBouncer connection pooler"
    )

    @model_validator(mode="after")
    def validate_pool_configuration(self) -> Any:
        if self.pool_min_size > self.pool_max_size:
            raise ValueError("POSTGRES_POOL_MIN cannot exceed POSTGRES_POOL_MAX")
        if (
            self.pool_timeout_seconds <= 0
            or self.statement_timeout_seconds <= 0
            or self.statement_timeout_ms <= 0
        ):
            raise ValueError(
                "Database connection and statement timeouts must be positive"
            )
        return self

    def _build_dsn(
        self,
        host: str,
        port: int,
        db_name: str,
        user: str | None = None,
        password: str | None = None,
    ) -> str:
        u = quote_plus(user if user is not None else self.user)
        p = quote_plus(password if password is not None else self.password)
        return f"postgresql://{u}:{p}@{host}:{port}/{db_name}"

    @property
    def dsn(self) -> str:
        return self._build_dsn(self.host, self.port, self.db_name)

    @property
    def admin_dsn(self) -> str:
        return self._build_dsn(
            self.host,
            self.port,
            self.db_name,
            user=self.admin_user or self.user,
            password=self.admin_password
            if self.admin_password is not None
            else self.password,
        )

    @property
    def read_replica_dsn(self) -> str:
        if self.read_replica_host:
            return self._build_dsn(
                self.read_replica_host, self.read_replica_port, self.db_name
            )
        return self.dsn

    @property
    def pgbouncer_dsn(self) -> str:
        if self.pgbouncer_host:
            return self._build_dsn(
                self.pgbouncer_host, self.pgbouncer_port, self.db_name
            )
        return self.dsn

    @property
    def effective_write_dsn(self) -> str:
        if self.use_pgbouncer and self.pgbouncer_host:
            return self.pgbouncer_dsn
        return self.dsn

    @property
    def effective_read_dsn(self) -> str:
        if self.replica_enabled and self.read_replica_host:
            return self.read_replica_dsn
        if self.use_pgbouncer and self.pgbouncer_host:
            return self._build_dsn(
                self.pgbouncer_host, self.pgbouncer_port, f"{self.db_name}_read"
            )
        return self.effective_write_dsn

    def get_service_pool_config(
        self, service_name: str | None = None
    ) -> dict[str, float | int]:
        svc = service_name or os.getenv("SERVICE_NAME") or os.getenv("APP_NAME") or ""
        svc_key = svc.lower().strip()
        profile = SERVICE_POOL_PROFILES.get(svc_key)
        if profile:
            default_min, default_max, default_conn_timeout, default_stmt_timeout = (
                profile
            )
        else:
            default_min = self.pool_min_size
            default_max = self.pool_max_size
            default_conn_timeout = self.pool_timeout_seconds
            default_stmt_timeout = self.statement_timeout_seconds
        min_s = int(os.getenv("POSTGRES_POOL_MIN", default_min))
        max_s = int(os.getenv("POSTGRES_POOL_MAX", default_max))
        conn_t = float(os.getenv("POSTGRES_POOL_TIMEOUT", default_conn_timeout))
        stmt_t = float(os.getenv("POSTGRES_STATEMENT_TIMEOUT", default_stmt_timeout))
        if min_s < 1 or max_s < min_s or conn_t <= 0 or stmt_t <= 0:
            raise ValueError("Invalid PostgreSQL pool bounds or timeout override")
        if profile and (min_s < default_min or max_s > default_max):
            raise ValueError(
                f"Pool override for {svc_key} must remain within [{default_min}, {default_max}]"
            )
        if profile and (conn_t > default_conn_timeout or stmt_t > default_stmt_timeout):
            raise ValueError(
                f"Timeout overrides for {svc_key} cannot exceed the documented service profile"
            )
        return {
            "pool_min_size": min_s,
            "pool_max_size": max_s,
            "pool_timeout_seconds": conn_t,
            "statement_timeout_seconds": stmt_t,
            "statement_timeout_ms": int(stmt_t * 1000),
        }

    @classmethod
    def load(cls) -> "DatabaseSettings":
        aliases = {
            "host": "POSTGRES_HOST",
            "port": "POSTGRES_PORT",
            "db_name": "POSTGRES_DB",
            "user": "POSTGRES_USER",
            "password": "POSTGRES_PASSWORD",
            "admin_user": "POSTGRES_ADMIN_USER",
            "admin_password": "POSTGRES_ADMIN_PASSWORD",
            "migration_user": "POSTGRES_MIGRATION_USER",
            "pool_min_size": "POSTGRES_POOL_MIN",
            "pool_max_size": "POSTGRES_POOL_MAX",
            "pool_timeout_seconds": "POSTGRES_POOL_TIMEOUT",
            "statement_timeout_seconds": "POSTGRES_STATEMENT_TIMEOUT",
            "statement_timeout_ms": "POSTGRES_STATEMENT_TIMEOUT_MS",
            "allow_dev_fallback": "ALLOW_DEV_DB_FALLBACK",
            "read_replica_host": "POSTGRES_READ_REPLICA_HOST",
            "read_replica_port": "POSTGRES_READ_REPLICA_PORT",
            "replica_enabled": "POSTGRES_REPLICA_ENABLED",
            "replica_fallback_to_primary": "POSTGRES_REPLICA_FALLBACK",
            "replica_max_lag_seconds": "POSTGRES_REPLICA_MAX_LAG",
            "pgbouncer_host": "PGBOUNCER_HOST",
            "pgbouncer_port": "PGBOUNCER_PORT",
            "use_pgbouncer": "USE_PGBOUNCER",
        }
        return cls.load_from_env(prefix="POSTGRES", aliases=aliases)
