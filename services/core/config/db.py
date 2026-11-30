"""
Database Domain Settings.
"""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class DatabaseSettings(BaseDomainSettings):
    host: str = Field(default="localhost", description="PostgreSQL host")
    port: int = Field(default=5432, description="PostgreSQL port")
    db_name: str = Field(default="travelbrain", description="PostgreSQL database name")
    user: str = Field(default="travelbrain", description="PostgreSQL user")
    password: str = Field(
        default="travelbrain_pg_pass_2026", description="PostgreSQL password"
    )
    pool_min_size: int = Field(default=2, description="Minimum pool size")
    pool_max_size: int = Field(default=10, description="Maximum pool size")
    pool_timeout_seconds: float = Field(
        default=5.0, description="Connection acquire timeout in seconds"
    )
    statement_timeout_seconds: float = Field(
        default=10.0, description="Statement timeout in seconds"
    )
    statement_timeout_ms: int = Field(
        default=10000, description="Statement timeout in milliseconds"
    )
    ssl_mode: str = Field(default="prefer", description="SSL mode")
    allow_dev_fallback: bool = Field(
        default=False,
        description="Allow controlled in-memory fallback in development profile only",
    )
    read_replica_host: str | None = Field(
        default=None, description="PostgreSQL read replica host"
    )
    read_replica_port: int = Field(
        default=5432, description="PostgreSQL read replica port"
    )

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.db_name}"

    @property
    def read_replica_dsn(self) -> str:
        if self.read_replica_host:
            return f"postgresql://{self.user}:{self.password}@{self.read_replica_host}:{self.read_replica_port}/{self.db_name}"
        return self.dsn

    @classmethod
    def load(cls) -> "DatabaseSettings":
        aliases = {
            "host": "POSTGRES_HOST",
            "port": "POSTGRES_PORT",
            "db_name": "POSTGRES_DB",
            "user": "POSTGRES_USER",
            "password": "POSTGRES_PASSWORD",
            "pool_min_size": "POSTGRES_POOL_MIN",
            "pool_max_size": "POSTGRES_POOL_MAX",
            "pool_timeout_seconds": "POSTGRES_POOL_TIMEOUT",
            "statement_timeout_seconds": "POSTGRES_STATEMENT_TIMEOUT",
            "statement_timeout_ms": "POSTGRES_STATEMENT_TIMEOUT_MS",
            "allow_dev_fallback": "ALLOW_DEV_DB_FALLBACK",
            "read_replica_host": "POSTGRES_READ_REPLICA_HOST",
            "read_replica_port": "POSTGRES_READ_REPLICA_PORT",
        }
        return cls.load_from_env(prefix="POSTGRES", aliases=aliases)
