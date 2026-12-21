"""
FastAPI Dependency Injection Providers and Shared Resource Lifespan Management (Step 27).
"""

import logging
from typing import Any

import httpx

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None  # type: ignore[assignment]
from services.common.providers.registry import ProviderRegistry, get_global_registry
from services.core.config import Settings, get_settings
from services.core.lifecycle.teardown import get_teardown_registry
from services.shared.http_client import get_httpx_client
from services.shared.redis_client import get_redis_client

logger = logging.getLogger("travelbrain.dependencies")


def get_settings_dep() -> Settings:
    """Dependency injection provider for application Settings."""
    return get_settings()


async def get_redis_dep() -> Any:
    """Dependency injection provider for async Redis client."""
    return await get_redis_client()


async def get_http_client_dep() -> httpx.AsyncClient:
    """Dependency injection provider for shared HTTPX AsyncClient."""
    return await get_httpx_client()


def get_provider_registry_dep() -> ProviderRegistry:
    """Dependency injection provider for global ProviderRegistry."""
    return get_global_registry()


async def register_shared_teardown_callbacks() -> None:
    """Register teardown callbacks for shared resources with central registry."""
    teardown_reg = get_teardown_registry()

    async def _close_http() -> Any:
        client = await get_httpx_client()
        if client and hasattr(client, "is_closed") and not client.is_closed:
            await client.aclose()
            logger.info("Closed shared HTTPX async client")

    async def _close_redis() -> Any:
        client = await get_redis_client()
        if client and hasattr(client, "aclose"):
            await client.aclose()
            logger.info("Closed shared Redis async client")

    teardown_reg.register("shared_httpx_client", _close_http)
    teardown_reg.register("shared_redis_client", _close_redis)
