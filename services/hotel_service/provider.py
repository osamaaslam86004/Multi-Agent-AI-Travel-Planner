"""
Hotel Provider with 3-Tier Fallback Architecture, Bounded Locking, and Freshness Contracts (P5-B05, P5-B06, P5-B07, P5-B08, P5-B09, P5-B14, P5-B15).
Updated for Phase 5.2 Hotel Agent Expansion (Step 12, Step 13, Step 14).
"""

import asyncio
import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any, cast

aioredis: Any
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
MultiServerMCPClient: Any
try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except ImportError:
    MultiServerMCPClient = None
from services.common.locks import BoundedLockManager
from services.common.providers.contracts import ProviderContext
from services.common.providers.execution import ProviderDeadlineConfig
from services.common.providers.registry import (
    ProviderRegistry,
    global_provider_registry,
)
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.hotel_service")
APPROVED_HOTEL_TOOLS = {
    "duckduckgo_search",
    "ddg_search",
    "search",
    "web_search",
    "tavily_search",
}


class HotelProvider:
    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/2")
        )
        self._redis: Any = None
        self._mcp_client: Any = None
        self._tavily_mcp_client: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)

    def _resolve_mcp_command(self) -> str:
        try:
            cmd = get_settings().mcp.hotel_mcp_command
            if cmd:
                return str(cmd)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings hotel_mcp_command not found: %s", exc)
        return os.getenv("DUCKDUCKGO_MCP_COMMAND", "duckduckgo-mcp")

    def _resolve_tavily_command(self) -> str:
        try:
            cmd = getattr(get_settings().mcp, "tavily_mcp_command", None)
            if cmd:
                return str(cmd)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings tavily_mcp_command error: %s", exc)
        return os.getenv("TAVILY_MCP_COMMAND", "tavily-mcp")

    def _resolve_timeout(self) -> float:
        try:
            return float(get_settings().mcp.mcp_timeout_seconds)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings mcp_timeout_seconds error: %s", exc)
            return 15.0

    async def get_redis(self) -> Any:
        if self._redis is not None:
            return self._redis
        if aioredis is not None:
            try:
                self._redis = aioredis.from_url(
                    self.redis_url,
                    password=os.getenv("REDIS_PASSWORD", "") or None,
                    encoding="utf-8",
                    decode_responses=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Hotel Redis init error: %s", exc)
                return None
        return self._redis

    async def get_mcp_client(self) -> Any:
        if self._mcp_client is None:
            if MultiServerMCPClient is None:
                raise RuntimeError("langchain_mcp_adapters library not installed")
            cmd = self._resolve_mcp_command()
            args_env = os.getenv("DUCKDUCKGO_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            server_config = {
                "duckduckgo": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {},
                }
            }
            self._mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._mcp_client

    async def get_tavily_mcp_client(self) -> Any:
        if self._tavily_mcp_client is None:
            if MultiServerMCPClient is None:
                raise RuntimeError("langchain_mcp_adapters library not installed")
            cmd = self._resolve_tavily_command()
            args_env = os.getenv("TAVILY_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            server_config = {
                "tavily": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {"TAVILY_API_KEY": os.getenv("TAVILY_API_KEY", "")},
                }
            }
            self._tavily_mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._tavily_mcp_client

    async def close(self) -> None:
        for client_attr in ("_mcp_client", "_tavily_mcp_client"):
            client = getattr(self, client_attr, None)
            if client is not None:
                for method in ("close", "aclose"):
                    if hasattr(client, method):
                        try:
                            res = getattr(client, method)()
                            if asyncio.iscoroutine(res):
                                await res
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("Ignoring MCP client close error: %s", exc)
                        break
                setattr(self, client_attr, None)
        if self._redis is not None:
            try:
                await self._redis.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignoring Redis close error: %s", exc)
            self._redis = None

    def _cache_key(
        self,
        destination: str | None = None,
        dates: str | None = None,
        pax: int = 1,
        tenant_id: str = "default",
    ) -> str:
        dest = (destination or "").strip().lower()
        dt = (dates or "").strip().lower()
        raw = f"{tenant_id}:{dest}:{dt}:{pax}"
        h = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return f"hotel:cache:{tenant_id}:{h}"

    async def search_hotels(
        self,
        query: str,
        destination: str | None = None,
        dates: str | None = None,
        pax: int = 1,
        tenant_id: str = "default",
        context: ProviderContext | None = None,
    ) -> ProviderResult:
        target_location = destination or query
        cache_key = self._cache_key(target_location, dates, pax, tenant_id)
        r = None
        try:
            r = await self.get_redis()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hotel Redis access failed: %s", exc)
        if r:
            try:
                cached_data = await r.get(cache_key)
                if cached_data:
                    logger.info(
                        "Hotel cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    res = ProviderResult(**json.loads(cached_data))
                    res.cached = True
                    if res.expires_at:
                        try:
                            if datetime.now(UTC) > datetime.fromisoformat(
                                res.expires_at
                            ):
                                res.is_stale = True
                        except Exception:  # noqa: BLE001
                            logger.debug("Suppressed exception in fallback handler")
                    res.status = "STALE" if res.is_stale else "CACHED"
                    return res
            except Exception as exc:  # noqa: BLE001
                logger.warning("Hotel cache read failed (%s): %s", cache_key, exc)
        async with self.lock_manager.lock(cache_key):
            if r:
                try:
                    cached_data = await r.get(cache_key)
                    if cached_data:
                        res = ProviderResult(**json.loads(cached_data))
                        res.cached = True
                        if res.expires_at:
                            try:
                                if datetime.now(UTC) > datetime.fromisoformat(
                                    res.expires_at
                                ):
                                    res.is_stale = True
                            except Exception:  # noqa: BLE001
                                logger.debug("Suppressed exception in fallback handler")
                        res.status = "STALE" if res.is_stale else "CACHED"
                        return res
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Hotel cache re-read failed (%s): %s", cache_key, exc
                    )
            results = await self._execute_tiered_search(
                target_location, tenant_id, context=context, dates=dates
            )
            now_utc = datetime.now(UTC)
            results.fetched_at = results.fetched_at or now_utc.isoformat()
            results.expires_at = (
                results.expires_at or (now_utc + timedelta(seconds=43200)).isoformat()
            )
            results.freshness_seconds = results.freshness_seconds or 43200
            if r and not results.degraded:
                try:
                    await r.setex(cache_key, 43200, json.dumps(results.model_dump()))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Hotel cache write failed (%s): %s", cache_key, exc)
            return results

    async def _execute_tiered_search(
        self,
        target_location: str,
        tenant_id: str = "default",
        *,
        context: ProviderContext | None = None,
        dates: str | None = None,
    ) -> ProviderResult:
        provider_context = context or ProviderContext(tenant_id=tenant_id)
        timeout = float(get_settings().mcp.mcp_timeout_seconds)

        async def fallback_hotels(
            query: str = "",
            destination: str | None = None,
            dates: str | None = None,
            tenant_id: str = "default",
            **_: Any,
        ) -> ProviderResult:
            return self._fallback_hotels(destination or query or target_location)

        from services.hotel_service.adapters.duckduckgo_mcp import (
            DuckDuckGoMCPAdapter,
        )
        from services.hotel_service.adapters.tavily_mcp import TavilyMCPAdapter

        request_registry = ProviderRegistry()
        request_registry.register(TavilyMCPAdapter(self))
        request_registry.register(DuckDuckGoMCPAdapter(self))
        return await global_provider_registry.execution_engine.execute_with_failover(
            registry=request_registry,
            domain="hotel",
            operation="search",
            context=provider_context,
            fallback_func=fallback_hotels,
            deadline_config=ProviderDeadlineConfig(
                overall_timeout_seconds=timeout,
                agent_deadline_seconds=max(timeout, provider_context.deadline_seconds),
            ),
            query=target_location,
            destination=target_location,
            dates=dates,
            tenant_id=tenant_id,
        )

    async def _fetch_tavily_hotels(self, location: str) -> str:
        search_query = f"Recommended hotels accommodations rates in {location}"
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_tavily_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from Tavily MCP server")
            matching = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_HOTEL_TOOLS
            ]
            if not matching:
                raise RuntimeError(
                    "No approved Tavily hotel search tool found in allowlist"
                )
            search_tool = matching[0]
            raw_res = await search_tool.ainvoke({"query": search_query})
            return str(raw_res).strip()

    async def _fetch_duckduckgo_mcp(self, location: str) -> str:
        search_query = f"Best recommended hotels accommodations in {location}"
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from DuckDuckGo MCP server")
            matching = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_HOTEL_TOOLS
            ]
            if not matching:
                raise RuntimeError("No approved hotel search tool found in allowlist")
            search_tool = matching[0]
            raw_res = await search_tool.ainvoke({"query": search_query})
            return str(raw_res).strip()

    def _fallback_hotels(self, location: str) -> ProviderResult:
        lines = [
            f"Hotel Information for '{location}' [ESTIMATE / UNVERIFIED FALLBACK]:",
            "- Status: Live accommodation data unavailable (degraded fallback).",
            f"- Recommended Hotel Ranges in {location}:",
            "  1. Luxury: 5-Star City Center Grand Hotel ($300 - $550/night) - Full amenities, spa.",
            "  2. Mid-Range: Modern Historic District Hotel ($140 - $220/night) - Breakfast included.",
            "  3. Value: Metro-adjacent Aparthotel ($60 - $110/night) - Clean, fast Wi-Fi.",
            "- Note: Prices are historical range estimates. No live availability or booking link guaranteed.",
        ]
        text = "\n".join(lines)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="fallback",
            degraded=True,
            status="FALLBACK",
            domain="hotel",
            provider_id="fallback",
            provider_name="Hotel Fallback Estimates",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=3600)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )


try:
    from services.hotel_service.adapters.duckduckgo_mcp import DuckDuckGoMCPAdapter
    from services.hotel_service.adapters.tavily_mcp import TavilyMCPAdapter

    _h_inst = HotelProvider()
    global_provider_registry.register(TavilyMCPAdapter(_h_inst))
    global_provider_registry.register(DuckDuckGoMCPAdapter(_h_inst))
except Exception as _e:  # noqa: BLE001
    logger.debug("Registry auto-registration skipped for HotelProvider: %s", _e)
