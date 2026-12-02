import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_engine_from_config

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)
target_metadata = None


def get_url() -> str | URL:
    try:
        from services.core.config import get_settings

        db_cfg = get_settings().db
        user = getattr(db_cfg, "migration_user", None) or getattr(
            db_cfg, "user", "travelbrain"
        )
        password = getattr(db_cfg, "password", None) or os.getenv(
            "POSTGRES_PASSWORD", ""
        )
        host = getattr(db_cfg, "host", "localhost")
        port = int(getattr(db_cfg, "port", 5432))
        db_name = getattr(db_cfg, "db_name", "travelbrain")
        return URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host=host,
            port=port,
            database=db_name,
        )
    except (ImportError, AttributeError, RuntimeError, ValueError, OSError):
        url = os.getenv("DATABASE_URL")
        if url:
            if url.startswith("postgresql://"):
                url = url.replace("postgresql://", "postgresql+psycopg://", 1)
            return url
        user = os.getenv("POSTGRES_USER", "travelbrain")
        password = os.getenv("POSTGRES_PASSWORD", "")
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = int(os.getenv("POSTGRES_PORT", "5432"))
        db_name = os.getenv("POSTGRES_DB", "travelbrain")
        return URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host=host,
            port=port,
            database=db_name,
        )


def run_migrations_offline() -> None:
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = get_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop and loop.is_running():
            from sqlalchemy import engine_from_config

            configuration = config.get_section(config.config_ini_section) or {}
            configuration["sqlalchemy.url"] = get_url()
            connectable = engine_from_config(
                configuration,
                prefix="sqlalchemy.",
                poolclass=pool.NullPool,
            )
            with connectable.connect() as connection:
                do_run_migrations(connection)
        else:
            asyncio.run(run_async_migrations())
    except (
        ImportError,
        AttributeError,
        RuntimeError,
        ValueError,
        OSError,
        TimeoutError,
    ):
        from sqlalchemy import engine_from_config

        configuration = config.get_section(config.config_ini_section) or {}
        configuration["sqlalchemy.url"] = get_url()
        connectable = engine_from_config(
            configuration,
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )
        with connectable.connect() as connection:
            do_run_migrations(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
