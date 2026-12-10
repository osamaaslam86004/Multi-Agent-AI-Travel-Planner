"""
Hotel Provider with 3-Tier Enterprise Fallback Architecture & ProviderRegistry Standard:
Tier 1: Tavily MCP Server (Primary Default)
Tier 2: DuckDuckGo MCP Server via stdio (Secondary Fallback)
Tier 3: Static Accommodation Heuristics (Tertiary Hardcoded Fallback)
"""

import asyncio
import hashlib
import json
import logging
import os
from typing import Any, cast

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None

try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except ImportError:
    MultiServerMCPClient = None

try:
    from tavily import TavilyClient
except ImportError:
    TavilyClient = None

from services.common.providers.registry import global_provider_registry
from services.common.resilience import CircuitBreaker
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.hotel_service")

tavily_breaker = CircuitBreaker("TavilyHotelBreaker", fail_max=3, reset_timeout=30.0)
mcp_breaker = CircuitBreaker("DuckDuckGoMCPBreaker", fail_max=3, reset_timeout=20.0)

APPROVED_HOTEL_TOOLS = {
    "duckduckgo_search",
    "ddg_search",
    "search",
    "web_search",
    "tavily_search",
}


class HotelProvider:
    """Manages accommodation searches via a 3-Tier Enterprise Fallback Architecture."""

    def __init__(self, redis_url: str | None = None):
        self._single_flight_locks: dict[str, asyncio.Lock] = {}
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/2")
        )
        self._redis: Any = None
        self._tavily_mcp_client: Any = None
        self._ddg_mcp_client: Any = None
        self.tavily_breaker = tavily_breaker
        self.mcp_breaker = mcp_breaker
        self._register_adapters()

    def _register_adapters(self) -> None:
        """Register adapters with global ProviderRegistry."""
        try:
            from services.hotel_service.adapters.duckduckgo_mcp import (
                DuckDuckGoMCPAdapter,
            )
            from services.hotel_service.adapters.tavily_mcp import (
                TavilyMCPAdapter,
            )

            global_provider_registry.register(TavilyMCPAdapter(provider=self))
            global_provider_registry.register(DuckDuckGoMCPAdapter(provider=self))
        except Exception as exc:
            logger.debug("Hotel adapters registration deferred: %s", exc)

    def _resolve_tavily_api_key(self) -> str:
        try:
            cfg_key = get_settings().mcp.tavily_api_key
            if cfg_key:
                return cfg_key.strip()
        except Exception:
            pass
        return (os.getenv("TAVILY_API_KEY", "") or os.getenv("TAVILY_KEY", "")).strip()

    def _resolve_tavily_mcp_command(self) -> str:
        try:
            cfg_cmd = get_settings().mcp.tavily_mcp_command
            if cfg_cmd:
                return cfg_cmd
        except Exception:
            pass
        return os.getenv("TAVILY_MCP_COMMAND", "tavily-mcp")

    def _resolve_ddg_mcp_command(self) -> str:
        try:
            cfg_cmd = (
                get_settings().mcp.duckduckgo_mcp_command
                or get_settings().mcp.hotel_mcp_command
            )
            if cfg_cmd:
                return cfg_cmd
        except Exception:
            pass
        return os.getenv("DUCKDUCKGO_MCP_COMMAND", "duckduckgo-mcp")

    async def get_redis(self) -> Any:
        if self._redis is not None:
            return self._redis
        if aioredis is None:
            return None
        self._redis = aioredis.from_url(
            self.redis_url,
            password=os.getenv("REDIS_PASSWORD", "") or None,
            encoding="utf-8",
            decode_responses=True,
        )
        return self._redis

    async def get_tavily_mcp_client(self) -> Any:
        if MultiServerMCPClient is None:
            raise RuntimeError("langchain_mcp_adapters library not installed")
        if self._tavily_mcp_client is None:
            cmd = self._resolve_tavily_mcp_command()
            args_env = os.getenv("TAVILY_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            api_key = self._resolve_tavily_api_key()
            server_config = {
                "tavily": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {"TAVILY_API_KEY": api_key},
                }
            }
            self._tavily_mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._tavily_mcp_client

    async def get_duckduckgo_mcp_client(self) -> Any:
        if MultiServerMCPClient is None:
            raise RuntimeError("langchain_mcp_adapters library not installed")
        if self._ddg_mcp_client is None:
            cmd = self._resolve_ddg_mcp_command()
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
            self._ddg_mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._ddg_mcp_client

    async def close(self) -> None:
        for client_attr in ("_tavily_mcp_client", "_ddg_mcp_client"):
            client = getattr(self, client_attr, None)
            if client is not None:
                for method in ("close", "aclose"):
                    if hasattr(client, method):
                        try:
                            res = getattr(client, method)()
                            if asyncio.iscoroutine(res):
                                await res
                        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
                            logger.warning(
                                f"Error closing hotel MCP client ({client_attr}): {exc}"
                            )
                        break
                setattr(self, client_attr, None)
        if self._redis is not None:
            try:
                await self._redis.close()
            except Exception as exc:
                logger.debug(f"Ignoring Redis close error during shutdown: {exc}")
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
    ) -> ProviderResult:
        target_location = destination or query
        r = None
        try:
            r = await self.get_redis()
        except Exception as exc:
            logger.debug("Hotel Redis init skipped: %s", exc)

        cache_key = self._cache_key(target_location, dates, pax, tenant_id)
        if r:
            try:
                cached_data = await r.get(cache_key)
                if cached_data:
                    logger.info(
                        "Hotel cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    data_dict = json.loads(cached_data)
                    return ProviderResult(**data_dict)
            except Exception as exc:
                logger.warning("Hotel cache read failed (%s): %s", cache_key, exc)

        if cache_key not in self._single_flight_locks:
            self._single_flight_locks[cache_key] = asyncio.Lock()

        async with self._single_flight_locks[cache_key]:
            if r:
                try:
                    cached_data = await r.get(cache_key)
                    if cached_data:
                        data_dict = json.loads(cached_data)
                        return ProviderResult(**data_dict)
                except Exception as exc:
                    logger.warning(
                        "Hotel cache re-read failed (%s): %s", cache_key, exc
                    )

            results = await self._execute_tiered_search(target_location)
            if r and not results.degraded:
                try:
                    payload = (
                        results.model_dump()
                        if hasattr(results, "model_dump")
                        else results.dict()
                    )
                    await r.setex(cache_key, 43200, json.dumps(payload))
                except Exception as exc:
                    logger.warning("Hotel cache write failed (%s): %s", cache_key, exc)
            return results

    async def _execute_tiered_search(self, target_location: str) -> ProviderResult:
        # Tier 1: Tavily MCP Server (Default)
        try:
            text = await self.tavily_breaker.call(
                self._fetch_tavily_mcp, target_location
            )
            return ProviderResult(text=text, source="tavily_mcp", degraded=False)
        except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
            logger.warning(
                f"Tier 1 (Tavily MCP Server) failed for '{target_location}': {exc}. Failing over to Tier 2 (DuckDuckGo MCP)..."
            )

        # Tier 2: DuckDuckGo MCP Server
        try:
            text = await self.mcp_breaker.call(
                self._fetch_duckduckgo_mcp, target_location
            )
            return ProviderResult(text=text, source="duckduckgo_mcp", degraded=False)
        except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
            logger.warning(
                f"Tier 2 (DuckDuckGo MCP) failed for '{target_location}': {exc}. Failing over to Tier 3 (Hardcoded Fallback)..."
            )

        # Tier 3: Hardcoded Hotels Fallback
        return self._fallback_hotels(target_location)

    async def _fetch_tavily_mcp(self, location: str) -> str:
        api_key = self._resolve_tavily_api_key()
        if not api_key:
            return await self._fetch_tavily_api_fallback(location)

        search_query = f"Best recommended hotels accommodations in {location}"
        try:
            async with asyncio.timeout(10.0):
                client = await self.get_tavily_mcp_client()
                tools = await client.get_tools()
                if not tools:
                    raise RuntimeError("No tools discovered from Tavily MCP server")
                tool = tools[0]
                args = {"query": search_query}
                raw_res = await tool.ainvoke(args)
                normalized = self._normalize_mcp_output(raw_res)
                if not normalized or not normalized.strip():
                    raise RuntimeError("Tavily MCP tool returned empty output")
                return normalized.strip()
        except Exception as exc:
            logger.debug(
                f"Tavily MCP tool call failed: {exc}, attempting Tavily API search..."
            )
            return await self._fetch_tavily_api_fallback(location)

    async def _fetch_tavily_api_fallback(self, location: str) -> str:
        api_key = self._resolve_tavily_api_key()
        if TavilyClient is None or not api_key:
            raise ValueError("Tavily API key not configured or client missing")

        def _sync_search():
            client = TavilyClient(api_key=api_key)
            return client.search(
                query=f"Best recommended hotels accommodations in {location}",
                search_depth="advanced",
                max_results=5,
            )

        response = await asyncio.to_thread(_sync_search)
        snippets = [
            f"- {item.get('title')}: {item.get('content')}"
            for item in response.get("results", [])
            if item.get("title") or item.get("content")
        ]
        res_text = "\n".join(snippets).strip()
        if not res_text:
            raise RuntimeError("Tavily API returned empty hotel results")
        return res_text

    async def _fetch_duckduckgo_mcp(self, location: str) -> str:
        search_query = f"Best recommended hotels accommodations in {location}"
        async with asyncio.timeout(10.0):
            client = await self.get_duckduckgo_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from DuckDuckGo MCP server")
            matching_tools = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_HOTEL_TOOLS
            ]
            search_tool = matching_tools[0] if matching_tools else tools[0]
            args = {"query": search_query}
            if hasattr(search_tool, "args_schema") and search_tool.args_schema:
                schema_fields = getattr(
                    search_tool.args_schema, "model_fields", {}
                ) or getattr(search_tool.args_schema, "__fields__", {})
                if "q" in schema_fields:
                    args = {"q": search_query}
                elif "keywords" in schema_fields:
                    args = {"keywords": search_query}
                elif "search_query" in schema_fields:
                    args = {"search_query": search_query}
            raw_res = await search_tool.ainvoke(args)
            normalized = self._normalize_mcp_output(raw_res)
            if not normalized or not normalized.strip():
                raise RuntimeError("DuckDuckGo MCP tool returned empty output")
            return normalized.strip()

    def _normalize_mcp_output(self, output: Any) -> str:
        if not output:
            return ""
        if isinstance(output, str):
            return output.strip()
        if isinstance(output, list):
            snippets = []
            for item in output:
                if isinstance(item, str) and item.strip():
                    snippets.append(f"- {item.strip()}")
                elif isinstance(item, dict):
                    title = item.get("title") or item.get("name") or ""
                    content = (
                        item.get("content")
                        or item.get("snippet")
                        or item.get("text")
                        or str(item)
                    )
                    snippets.append(
                        f"- {title}: {content}" if title else f"- {content}"
                    )
            return "\n".join(snippets).strip()
        if isinstance(output, dict):
            results = (
                output.get("results") or output.get("data") or output.get("content")
            )
            if results and results != output:
                return self._normalize_mcp_output(results)
            return json.dumps(output)
        return str(output).strip()

    def _fallback_hotels(self, location: str) -> ProviderResult:
        text = (
            f"Hotel Information for '{location}':\n"
            f"- Status: Live accommodation data unavailable (degraded fallback).\n"
            f"- Recommended Hotel Ranges in {location}:\n"
            f"  1. Luxury: 5-Star City Center Grand Hotel ($300 - $550/night) - Full amenities, spa, central location.\n"
            f"  2. Boutique / Mid-Range: Modern Historic District Hotel ($140 - $220/night) - High walkability, breakfast included.\n"
            f"  3. Value: Metro-adjacent Boutique Pod/Aparthotel ($60 - $110/night) - Clean, fast Wi-Fi, transit access."
        )
        return ProviderResult(text=text, source="fallback", degraded=True)
