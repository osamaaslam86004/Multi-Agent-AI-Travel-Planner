"""
Flight Provider with AviationStack MCP Server via stdio, Redis Caching, Single-Flight Locks, and Resilience.
Operating strictly via Model Context Protocol (MCP) tooling.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
from typing import Any, cast

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None

try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except ImportError:
    MultiServerMCPClient = None

from services.common.providers.registry import (
    ProviderRegistry,
    default_provider_registry,
)
from services.common.resilience import CircuitBreaker, resilient_execute
from services.common.schemas import ProviderResult
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.flight_service")

flight_breaker = CircuitBreaker("AviationStackBreaker", fail_max=4, reset_timeout=30.0)
flight_mcp_breaker = CircuitBreaker(
    "AviationStackMCPBreaker", fail_max=3, reset_timeout=20.0
)

APPROVED_FLIGHT_TOOLS = {
    "search_flights",
    "get_flight_status",
    "get_airport_info",
    "get_airline_info",
    "flight_search",
    "search_flight",
    "search",
}


class FlightProvider:
    """Manages flight lookup, tenant-scoped caching with single-flight locking, AviationStack MCP Server integration, and fallback."""

    def __init__(
        self,
        redis_url: str | None = None,
        api_key: str | None = None,
        mcp_command: str | None = None,
        timeout_seconds: float | None = None,
        registry: ProviderRegistry | None = None,
    ):
        self._single_flight_locks: dict[str, asyncio.Lock] = {}
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/1")
        )
        self._api_key = api_key
        self._mcp_command = mcp_command
        self._timeout_seconds = timeout_seconds
        self._redis: Any = None
        self._mcp_client: Any = None
        self.registry = registry or default_provider_registry

    def _resolve_api_key(self) -> str:
        if self._api_key is not None:
            return self._api_key.strip()
        try:
            cfg_key = get_settings().mcp.aviationstack_api_key
            if cfg_key:
                return cfg_key.strip()
        except Exception:
            pass
        key = (
            os.getenv("AVIATIONSTACK_API_KEY")
            or os.getenv("AVIATION_STACK_API_KEY")
            or ""
        )
        return key.strip()

    def _resolve_mcp_command(self) -> str:
        if self._mcp_command is not None:
            return self._mcp_command.strip()
        try:
            cfg_cmd = get_settings().mcp.flight_mcp_command
            if cfg_cmd:
                return cfg_cmd.strip()
        except Exception:
            pass
        return os.getenv("AVIATIONSTACK_MCP_COMMAND", "aviationstack-mcp").strip()

    def _resolve_timeout(self) -> float:
        if self._timeout_seconds is not None:
            return float(self._timeout_seconds)
        try:
            return float(get_settings().mcp.mcp_timeout_seconds)
        except Exception:
            return 15.0

    async def get_redis(self) -> Any:
        if self._redis is not None:
            return self._redis
        if aioredis is None:
            return None
        if self._redis is None:
            self._redis = aioredis.from_url(
                self.redis_url,
                password=os.getenv("REDIS_PASSWORD", "") or None,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._redis

    async def get_mcp_client(self) -> Any:
        if self._mcp_client is not None:
            return self._mcp_client
        if MultiServerMCPClient is None:
            raise RuntimeError("langchain_mcp_adapters library not installed")
        if self._mcp_client is None:
            cmd = self._resolve_mcp_command()
            api_key = self._resolve_api_key()
            args_env = os.getenv("AVIATIONSTACK_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            server_config = {
                "aviationstack": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {"AVIATION_STACK_API_KEY": api_key},
                }
            }
            self._mcp_client = MultiServerMCPClient(cast(Any, server_config))
        return self._mcp_client

    async def close(self) -> None:
        if self._mcp_client is not None:
            for method in ("close", "aclose"):
                if hasattr(self._mcp_client, method):
                    try:
                        res = getattr(self._mcp_client, method)()
                        if asyncio.iscoroutine(res):
                            await res
                    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
                        logger.warning("Error closing Flight MCP client: %s", exc)
                    break
            self._mcp_client = None
        if self._redis is not None:
            try:
                await self._redis.close()
            except (
                OSError,
                RuntimeError,
                ConnectionError,
                AttributeError,
                ValueError,
            ) as exc:
                logger.debug("Ignoring Redis close error during shutdown: %s", exc)
            self._redis = None

    def _cache_key(
        self,
        departure_city: str | None = None,
        destination: str | None = None,
        dates: str | None = None,
        pax: int = 1,
        tenant_id: str = "default",
    ) -> str:
        dep = (departure_city or "").strip().lower()
        dest = (destination or "").strip().lower()
        dt = (dates or "").strip().lower()
        raw = f"{tenant_id}:{dest}:{dep}:{dt}:{pax}"
        h = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return f"flight:cache:{tenant_id}:{h}"

    async def search_flights(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
        dates: str | None = None,
        pax: int = 1,
        tenant_id: str = "default",
    ) -> ProviderResult:
        redis = None
        try:
            redis = await self.get_redis()
        except Exception as exc:
            logger.debug("Flight Redis init skipped: %s", exc)
        cache_key = self._cache_key(
            departure_city, destination or query, dates, pax, tenant_id
        )
        if redis:
            try:
                cached_data = await redis.get(cache_key)
                if cached_data:
                    logger.info(
                        "Flight cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    return ProviderResult(**json.loads(cached_data))
            except Exception as exc:
                logger.warning("Flight cache read failed (%s): %s", cache_key, exc)

        if cache_key not in self._single_flight_locks:
            self._single_flight_locks[cache_key] = asyncio.Lock()
        async with self._single_flight_locks[cache_key]:
            if redis:
                try:
                    cached_data = await redis.get(cache_key)
                    if cached_data:
                        return ProviderResult(**json.loads(cached_data))
                except Exception as exc:
                    logger.warning(
                        "Flight cache re-read failed (%s): %s", cache_key, exc
                    )

            if not self._resolve_api_key():
                logger.info(
                    "AVIATIONSTACK_API_KEY not configured; returning degraded fallback for '%s'.",
                    query,
                )
                return await self._fallback_flights(
                    query=query,
                    departure_city=departure_city,
                    destination=destination,
                    dates=dates,
                )

            results: ProviderResult = await resilient_execute(
                breaker=flight_breaker,
                primary_func=self._fetch_flights,
                fallback_func=self._fallback_flights,
                query=query,
                departure_city=departure_city,
                destination=destination,
                dates=dates,
            )
            if redis and not results.degraded:
                try:
                    await redis.setex(
                        cache_key, 86400, json.dumps(results.model_dump())
                    )
                except Exception as exc:
                    logger.warning("Flight cache write failed (%s): %s", cache_key, exc)
            return results

    async def _fetch_flights(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
        dates: str | None = None,
    ) -> ProviderResult:
        errors: list[str] = []
        try:
            text = await flight_mcp_breaker.call(
                self._fetch_aviationstack_mcp,
                query=query,
                departure_city=departure_city,
                destination=destination,
            )
            if text and text.strip():
                return ProviderResult(
                    text=text, source="aviationstack_mcp", degraded=False
                )
            raise RuntimeError("AviationStack MCP returned empty output")
        except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
            errors.append(f"MCP: {exc}")
            logger.warning("AviationStack MCP failed: %s", exc)
        raise RuntimeError("Flight provider tiers exhausted: " + "; ".join(errors))

    @staticmethod
    def _tool_fields(tool: Any) -> dict[str, Any]:
        schema = getattr(tool, "args_schema", None)
        if not schema:
            return {}
        return (
            getattr(schema, "model_fields", None)
            or getattr(schema, "__fields__", None)
            or {}
        )

    @staticmethod
    def _build_flight_tool_args(tool: Any, query: str) -> dict[str, Any]:
        fields = FlightProvider._tool_fields(tool)
        if not fields:
            return {"query": query}
        args: dict[str, Any] = {}
        query_fields = (
            "query",
            "search_query",
            "keywords",
            "search",
            "flight",
            "flight_iata",
            "flight_number",
            "airline_name",
            "airline",
            "airport_iata_code",
            "airport",
            "iata_code",
        )
        for field in query_fields:
            if field in fields:
                args[field] = query
                break
        upper = query.upper()
        flight_match = re.search(r"\b([A-Z]{2,3}\d{1,4})\b", upper)
        airport_match = re.search(r"\b([A-Z]{3})\b", upper)
        for field in fields:
            field_lower = field.lower()
            if field in args:
                continue
            if field_lower in ("flight_iata", "flight_number") and flight_match:
                args[field] = flight_match.group(1)
            elif field_lower in ("airport_iata_code", "iata_code") and airport_match:
                args[field] = airport_match.group(1)
            elif field_lower in ("search", "query", "keywords", "search_query"):
                args[field] = query
        return args

    @staticmethod
    def _normalize_mcp_output(output: Any) -> str:
        if output is None:
            return ""
        if isinstance(output, str):
            return output.strip()
        if isinstance(output, (int, float, bool)):
            return str(output)
        if isinstance(output, dict):
            for key in ("text", "content", "result", "data", "output"):
                if key in output:
                    normalized = FlightProvider._normalize_mcp_output(output[key])
                    if normalized:
                        return normalized
            return json.dumps(output, ensure_ascii=False, default=str)
        if isinstance(output, list):
            parts = [FlightProvider._normalize_mcp_output(item) for item in output]
            return "\n".join(part for part in parts if part)
        if hasattr(output, "content"):
            return FlightProvider._normalize_mcp_output(output.content)
        if hasattr(output, "text"):
            return FlightProvider._normalize_mcp_output(output.text)
        return str(output)

    async def _fetch_aviationstack_mcp(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
    ) -> str:
        api_key = self._resolve_api_key()
        if not api_key:
            raise ValueError("AVIATION_STACK_API_KEY not configured")
        search_target = f"{departure_city or ''} to {destination or query}".strip()
        timeout_val = self._resolve_timeout()
        async with asyncio.timeout(timeout_val):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from AviationStack MCP")
            matching = [
                tool
                for tool in tools
                if getattr(tool, "name", "").lower() in APPROVED_FLIGHT_TOOLS
            ]
            if not matching:
                raise RuntimeError(
                    "No approved flight tool found in allowlist. Discovered: "
                    + ", ".join(getattr(t, "name", "?") for t in tools)
                )
            tool = matching[0]
            args = self._build_flight_tool_args(tool, search_target)
            output = await tool.ainvoke(args)
            normalized = self._normalize_mcp_output(output)
            if not normalized:
                raise RuntimeError(
                    f"MCP tool '{getattr(tool, 'name', '')}' returned empty data"
                )
            return normalized

    async def _fallback_flights(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
        dates: str | None = None,
    ) -> ProviderResult:
        dep = departure_city or "origin"
        dest = destination or query
        text = (
            f"Flight Information for '{dep}' to '{dest}':\n"
            f"- Status: Real-time flight data unavailable (degraded fallback).\n"
            f"- Note: Flight schedules and live prices could not be fetched from upstream providers."
        )
        return ProviderResult(text=text, source="fallback", degraded=True)
