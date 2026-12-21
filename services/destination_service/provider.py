"""
Destination Provider with Deterministic Priority Selection, Safety Strictness,
3-Tier Fallback Architecture, Bounded Locking, and MCP Integration (Phase 5.3 & Destination Provider Matrix).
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
from services.common.providers.registry import global_provider_registry
from services.common.resilience import CircuitBreaker
from services.common.schemas import ProviderResult
from services.core.config import get_settings
from services.destination_service.adapters import (
    DuckDuckGoMCPDestinationAdapter,
    GooglePlacesNewMCPAdapter,
    OfficialTourismWebMCPAdapter,
    OpenMeteoMCPAdapter,
    OSMOverpassMCPAdapter,
    PredictHQMCPAdapter,
    TavilyMCPDestinationAdapter,
    TripAdvisorContentMCPAdapter,
    USNPSMCPAdapter,
    WebResearchFallbackMCPAdapter,
)
from services.destination_service.contracts import (
    DestinationCapability,
)

logger = logging.getLogger("travelbrain.destination_service")
tavily_breaker = CircuitBreaker(
    "TavilyDestinationBreaker", fail_max=3, reset_timeout=30.0
)
mcp_breaker = CircuitBreaker(
    "DuckDuckGoDestinationMCPBreaker", fail_max=3, reset_timeout=20.0
)
APPROVED_DESTINATION_TOOLS = {
    "duckduckgo_search",
    "ddg_search",
    "search",
    "web_search",
    "tavily_search",
}


class DestinationProviderRegistry:
    """Registry wrapper enforcing platform > tenant > config disable precedence."""

    def __init__(self) -> None:
        self._disabled_providers: set[str] = set()

    def disable_provider(self, provider_id: str) -> None:
        self._disabled_providers.add(provider_id)

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id not in self._disabled_providers


class DestinationProvider:
    """Destination Research Provider facade with 3-tier MCP fallback and bounded locks (Step 15 & Step 16)."""

    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/2")
        )
        self._redis: Any = None
        self._mcp_client: Any = None
        self._tavily_mcp_client: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)
        self.tavily_breaker = tavily_breaker
        self.mcp_breaker = mcp_breaker
        self.registry_wrapper = DestinationProviderRegistry()

    def _resolve_mcp_command(self) -> str:
        try:
            cmd = getattr(get_settings().mcp, "duckduckgo_mcp_command", None)
            if cmd:
                return str(cmd)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings duckduckgo_mcp_command not found: %s", exc)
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
                logger.warning("Destination Redis init error: %s", exc)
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

    async def research_destination(
        self,
        destination: str,
        tenant_id: str = "default",
        operation: str = "destination.research",
    ) -> ProviderResult:
        """Executes destination research with 3-tier fallback and lock deduplication (Step 15 & 16)."""
        target = destination.strip() or "Global Destination"
        cache_key = f"dest_cache:{tenant_id}:{hashlib.sha256(target.lower().encode()).hexdigest()[:16]}"
        # Strict Safety Fallback Rule
        if operation == DestinationCapability.SAFETY.value:
            return await self._execute_safety_research(target, tenant_id)
        redis_client = await self.get_redis()
        if redis_client is not None:
            try:
                cached = await redis_client.get(cache_key)
                if cached:
                    val = json.loads(cached)
                    val["cached"] = True
                    return ProviderResult(**val)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Destination cache read error: %s", exc)
        async with self.lock_manager.lock(cache_key):
            # Double check cache
            if redis_client is not None:
                try:
                    cached = await redis_client.get(cache_key)
                    if cached:
                        val = json.loads(cached)
                        val["cached"] = True
                        return ProviderResult(**val)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Destination lock recheck error: %s", exc)
            result = await self._execute_tiered_research(target, tenant_id)
            if redis_client is not None and result and not result.degraded:
                try:
                    await redis_client.setex(
                        cache_key, 86400, json.dumps(result.model_dump())
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Destination cache write error: %s", exc)
            return result

    async def _execute_safety_research(
        self, target_dest: str, tenant_id: str
    ) -> ProviderResult:
        """Strict OFFICIAL-only safety advisory resolution. NEVER falls back to UGC or web search."""
        for adapter_id in ["official_tourism_web_mcp", "us_nps_mcp"]:
            if not self.registry_wrapper.is_enabled(adapter_id):
                continue
            adapter = global_provider_registry.get_adapter("destination", adapter_id)
            if adapter:
                try:
                    return await adapter.execute(
                        destination=target_dest, tenant_id=tenant_id
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Official safety provider %s failed: %s", adapter_id, exc
                    )
        # Fail closed for safety
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=f"Safety Advisory for {target_dest}: Official government safety advisory source unavailable.",
            source="official_safety_restricted",
            degraded=True,
            domain="destination",
            provider_id="official_safety_restricted",
            provider_name="Official Safety Restrictive Gateway",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(hours=12)).isoformat(),
            is_stale=False,
            is_estimate=True,
            error="SAFETY_OFFICIAL_SOURCE_UNAVAILABLE",
        )

    async def _execute_tiered_research(
        self, target_dest: str, tenant_id: str
    ) -> ProviderResult:
        # Tier 1: Tavily MCP Adapter
        adapter_tavily = global_provider_registry.select_adapter(
            "destination", "destination.research", tenant_id
        )
        if adapter_tavily:
            try:
                return await adapter_tavily.execute(
                    destination=target_dest, tenant_id=tenant_id
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Tier 1 (Tavily MCP Destination) failed for '%s': %s. Failing over to Tier 2...",
                    target_dest,
                    exc,
                )
        # Tier 2: DuckDuckGo MCP Adapter
        adapter_ddg = global_provider_registry.select_adapter(
            "destination", "destination.fallback_search", tenant_id
        )
        if adapter_ddg:
            try:
                return await adapter_ddg.execute(
                    destination=target_dest, tenant_id=tenant_id
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Tier 2 (DuckDuckGo MCP Destination) failed for '%s': %s. Failing over to Tier 3...",
                    target_dest,
                    exc,
                )
        # Tier 3: Hardcoded Fallback
        return self._fallback_destination(target_dest)

    async def _fetch_tavily_destination(self, destination: str) -> str:
        search_query = f"Destination travel guide overview attractions transit neighborhoods safety culture in {destination}"
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_tavily_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from Tavily MCP server")
            matching = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_DESTINATION_TOOLS
            ]
            if not matching:
                raise RuntimeError(
                    "No approved Tavily destination search tool found in allowlist"
                )
            search_tool = matching[0]
            raw_res = await search_tool.ainvoke({"query": search_query})
            return str(raw_res).strip()

    async def _fetch_duckduckgo_mcp(self, destination: str) -> str:
        search_query = f"Travel guide attractions neighborhoods safety in {destination}"
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from DuckDuckGo MCP server")
            matching = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_DESTINATION_TOOLS
            ]
            if not matching:
                raise RuntimeError(
                    "No approved destination search tool found in allowlist"
                )
            search_tool = matching[0]
            raw_res = await search_tool.ainvoke({"query": search_query})
            return str(raw_res).strip()

    def _fallback_destination(self, destination: str) -> ProviderResult:
        lines = [
            f"Destination Intelligence Overview for '{destination}' [ESTIMATE / UNVERIFIED FALLBACK]:",
            "- Status: Live destination research API unavailable (degraded fallback).",
            f"- Overview: {destination} is a prominent travel destination.",
            "- Key Attractions:",
            f"  1. Historic City Center of {destination} - Primary landmark district.",
            f"  2. {destination} Cultural & Art Museum - Central heritage gallery.",
            "- Transit Summary: Comprehensive public bus, metro, and taxi coverage available.",
            "- Neighborhoods:",
            "  1. Historic Quarter - Ideal for walking, historical tours, and local dining.",
            "  2. Arts & Cultural District - Popular for nightlife, museums, and boutique cafes.",
            "- Tourist Caution: Exercise normal awareness; verify direct monument entry ticket prices.",
            "- Safety Advisory: EXERCISE_NORMAL_PRECAUTIONS - Standard travel precautions apply.",
        ]
        text = "\n".join(lines)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="fallback",
            degraded=True,
            status="FALLBACK",
            domain="destination",
            provider_id="fallback",
            provider_name="Destination Fallback Estimates",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )


# Instantiate facade and register adapters in global provider registry
_dest_inst = DestinationProvider()
try:
    global_provider_registry.register(TavilyMCPDestinationAdapter(_dest_inst))
    global_provider_registry.register(DuckDuckGoMCPDestinationAdapter(_dest_inst))
    global_provider_registry.register(OfficialTourismWebMCPAdapter())
    global_provider_registry.register(USNPSMCPAdapter())
    global_provider_registry.register(OSMOverpassMCPAdapter())
    global_provider_registry.register(GooglePlacesNewMCPAdapter())
    global_provider_registry.register(PredictHQMCPAdapter())
    global_provider_registry.register(OpenMeteoMCPAdapter())
    global_provider_registry.register(TripAdvisorContentMCPAdapter())
    global_provider_registry.register(WebResearchFallbackMCPAdapter())
except Exception as _e:  # noqa: BLE001
    logger.debug(
        "Registry auto-registration skipped for DestinationProvider adapters: %s", _e
    )
