"""
Unified Redis Client Factory with Connection Pooling and Lifecycle Integration.
Gracefully handles environments where redis is optional.
"""

import logging
from typing import Any

aioredis: Any = None
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
from services.core.config import get_settings
from services.core.lifecycle.teardown import get_teardown_registry
from services.shared.exceptions import ServiceUnavailableError

logger = logging.getLogger("travelbrain.shared.redis")
_redis_client: Any = None


async def get_redis_client() -> Any:
    global _redis_client
    settings = get_settings()
    dev_fallback_allowed = settings.app.environment.lower() == "development" and bool(
        settings.db.allow_dev_fallback
    )
    if aioredis is None:
        if dev_fallback_allowed:
            logger.warning(
                "redis package unavailable; explicit development fallback enabled"
            )
            return None
        raise ServiceUnavailableError("Redis client package is unavailable")
    if _redis_client is None:
        _redis_client = aioredis.from_url(
            settings.redis.url,
            password=settings.redis.password or None,
            max_connections=settings.redis.max_connections,
            socket_timeout=settings.redis.socket_timeout_seconds,
            socket_connect_timeout=settings.redis.socket_connect_timeout_seconds,
            encoding="utf-8",
            decode_responses=True,
        )
        logger.info(
            f"Initialized unified Redis client connection to {settings.redis.url}"
        )
        registry = get_teardown_registry()
        registry.register("redis_client", close_redis_client)
    try:
        await _redis_client.ping()
    except (
        aioredis.RedisError,
        ConnectionError,
        OSError,
        TimeoutError,
        RuntimeError,
        AttributeError,
        ValueError,
    ) as exc:
        try:
            await _redis_client.aclose()
        except (
            aioredis.RedisError,
            ConnectionError,
            OSError,
            RuntimeError,
            AttributeError,
            ValueError,
        ):
            logger.debug("Failed to close unhealthy Redis client")
        _redis_client = None
        if dev_fallback_allowed:
            logger.warning(
                "Redis unavailable; explicit development fallback enabled: %s", exc
            )
            return None
        raise ServiceUnavailableError(f"Redis unavailable: {exc}") from exc
    return _redis_client


async def close_redis_client() -> None:
    global _redis_client
    if _redis_client is not None and aioredis is not None:
        try:
            await _redis_client.aclose()
            logger.info("Closed unified Redis client connection.")
        except (
            aioredis.RedisError,
            ConnectionError,
            OSError,
            RuntimeError,
            AttributeError,
            ValueError,
        ) as exc:
            logger.error(f"Error closing Redis client: {exc}")
        finally:
            _redis_client = None
