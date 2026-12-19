"""
Flight Provider with AviationStack MCP, Redis Caching, Bounded Single-Flight Locking,
Resilience, Normalization, and Connection Risk Intelligence (Phase 5.1 Steps 9, 10, 11).
Strictly uses AviationStack MCP server integration without REST client.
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
from services.flight_service.intelligence import (
    assess_connection_risk,
    rank_and_filter_flights,
)
from services.flight_service.normalizer import (
    normalize_raw_flight_text,
)

logger = logging.getLogger("travelbrain.flight_service")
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
    """Flight Service Facade with AviationStack MCP Adapter, Normalization, and Intelligence."""

    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/1")
        )
        self._redis: Any = None
        self._mcp_client: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)

    def _resolve_api_key(self) -> str:
        try:
            key = get_settings().mcp.aviationstack_api_key
            if key:
                return key.strip()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings aviationstack_api_key not found: %s", exc)
        return (
            os.getenv("AVIATION_STACK_API_KEY")
            or os.getenv("AVIATIONSTACK_API_KEY")
            or ""
        ).strip()

    def _resolve_mcp_command(self) -> str:
        try:
            cmd = get_settings().mcp.flight_mcp_command
            if cmd:
                return cmd
        except Exception as exc:  # noqa: BLE001
            logger.debug("Settings flight_mcp_command not found: %s", exc)
        return os.getenv("AVIATIONSTACK_MCP_COMMAND", "aviationstack-mcp")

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
                logger.warning("Flight Redis init error: %s", exc)
                return None
        return self._redis

    async def get_mcp_client(self) -> Any:
        if self._mcp_client is None:
            if MultiServerMCPClient is None:
                raise RuntimeError("langchain_mcp_adapters library not installed")
            cmd = self._resolve_mcp_command()
            args_env = os.getenv("AVIATIONSTACK_MCP_ARGS", "")
            args = args_env.split() if args_env else []
            server_config = {
                "aviationstack": {
                    "command": cmd,
                    "args": args,
                    "transport": "stdio",
                    "env": {"AVIATION_STACK_API_KEY": self._resolve_api_key()},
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
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Ignoring MCP client close error: %s", exc)
                    break
            self._mcp_client = None
        if self._redis is not None:
            try:
                await self._redis.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignoring Redis close error: %s", exc)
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
        context: ProviderContext | None = None,
    ) -> ProviderResult:
        cache_key = self._cache_key(
            departure_city, destination or query, dates, pax, tenant_id
        )
        redis = None
        try:
            redis = await self.get_redis()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Flight Redis access failed: %s", exc)
        if redis:
            try:
                cached_data = await redis.get(cache_key)
                if cached_data:
                    logger.info(
                        "Flight cache hit for key '%s' (tenant: %s)",
                        cache_key,
                        tenant_id,
                    )
                    res_dict = json.loads(cached_data)
                    res = ProviderResult(**res_dict)
                    res.cached = True
                    if res.expires_at:
                        try:
                            exp_dt = datetime.fromisoformat(res.expires_at)
                            if exp_dt.tzinfo is None:
                                exp_dt = exp_dt.replace(tzinfo=UTC)
                            if datetime.now(UTC) > exp_dt:
                                res.is_stale = True
                        except Exception:  # noqa: BLE001
                            logger.debug("Suppressed exception in fallback handler")
                    res.status = "STALE" if res.is_stale else "CACHED"
                    return res
            except Exception as exc:  # noqa: BLE001
                logger.warning("Flight cache read failed (%s): %s", cache_key, exc)
        async with self.lock_manager.lock(cache_key):
            if redis:
                try:
                    cached_data = await redis.get(cache_key)
                    if cached_data:
                        res_dict = json.loads(cached_data)
                        res = ProviderResult(**res_dict)
                        res.cached = True
                        if res.expires_at:
                            try:
                                exp_dt = datetime.fromisoformat(res.expires_at)
                                if datetime.now(UTC) > exp_dt:
                                    res.is_stale = True
                            except Exception:  # noqa: BLE001
                                logger.debug("Suppressed exception in fallback handler")
                        res.status = "STALE" if res.is_stale else "CACHED"
                        return res
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Flight cache re-read failed (%s): %s", cache_key, exc
                    )
            provider_context = context or ProviderContext(tenant_id=tenant_id)
            timeout = self._resolve_timeout()
            from services.flight_service.adapters.aviationstack_mcp import (
                AviationStackMCPAdapter,
            )

            request_registry = ProviderRegistry()
            request_registry.register(AviationStackMCPAdapter(self))
            execution_engine = global_provider_registry.execution_engine
            results = await execution_engine.execute_with_failover(
                registry=request_registry,
                domain="flight",
                operation="search",
                context=provider_context,
                fallback_func=self._fallback_flights,
                deadline_config=ProviderDeadlineConfig(
                    overall_timeout_seconds=timeout,
                    agent_deadline_seconds=max(
                        timeout, provider_context.deadline_seconds
                    ),
                ),
                query=query,
                departure_city=departure_city,
                destination=destination,
                dates=dates,
                tenant_id=tenant_id,
            )
            # Enrich structured_data with normalized FlightItineraryOffer & Intelligence
            offers = normalize_raw_flight_text(
                results.text,
                provider_id=results.provider_id or "aviationstack_mcp",
                tenant_id=tenant_id,
            )
            ranked_offers, diag = rank_and_filter_flights(offers)
            risk_assessments = [
                assess_connection_risk(off).model_dump() for off in ranked_offers
            ]
            if results.structured_data is None:
                results.structured_data = {}
            results.structured_data["normalized_offers"] = [
                off.model_dump() for off in ranked_offers
            ]
            results.structured_data["ranking_diagnostics"] = diag.model_dump()
            results.structured_data["connection_risk_assessments"] = risk_assessments
            now_utc = datetime.now(UTC)
            results.fetched_at = results.fetched_at or now_utc.isoformat()
            results.expires_at = (
                results.expires_at or (now_utc + timedelta(seconds=86400)).isoformat()
            )
            results.freshness_seconds = results.freshness_seconds or 86400
            if redis and not results.degraded:
                try:
                    await redis.setex(
                        cache_key, 86400, json.dumps(results.model_dump(), default=str)
                    )
                except Exception as exc:  # noqa: BLE001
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
            text = await self._fetch_aviationstack_mcp(
                query=query,
                departure_city=departure_city,
                destination=destination,
            )
            if text and text.strip():
                now_utc = datetime.now(UTC)
                return ProviderResult(
                    text=text,
                    source="aviationstack_mcp",
                    degraded=False,
                    schema_version="1.0",
                    domain="flight",
                    provider_id="aviationstack_mcp",
                    provider_name="AviationStack MCP Provider",
                    fetched_at=now_utc.isoformat(),
                    expires_at=(now_utc + timedelta(seconds=86400)).isoformat(),
                    is_stale=False,
                    is_estimate=False,
                )
            raise RuntimeError("AviationStack MCP returned empty output")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"MCP: {exc}")
            logger.warning("AviationStack MCP failed: %s", exc)
        raise RuntimeError("Flight provider tiers exhausted: " + "; ".join(errors))

    async def _fetch_aviationstack_mcp(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
    ) -> str:
        if not self._resolve_api_key():
            raise ValueError("AVIATION_STACK_API_KEY not configured")
        search_target = f"{departure_city or ''} to {destination or query}".strip()
        timeout = self._resolve_timeout()
        async with asyncio.timeout(timeout):
            client = await self.get_mcp_client()
            tools = await client.get_tools()
            if not tools:
                raise RuntimeError("No tools discovered from AviationStack MCP")
            matching = [
                t
                for t in tools
                if getattr(t, "name", "").lower() in APPROVED_FLIGHT_TOOLS
            ]
            if not matching:
                raise RuntimeError("No approved flight tool found in allowlist")
            tool = matching[0]
            output = await tool.ainvoke({"query": search_target})
            return str(output).strip()

    async def _fallback_flights(
        self,
        query: str,
        departure_city: str | None = None,
        destination: str | None = None,
        dates: str | None = None,
        tenant_id: str = "default",
        **_: Any,
    ) -> ProviderResult:
        dep = departure_city or "origin"
        dest = destination or query
        lines = [
            f"Flight Information for '{dep}' to '{dest}' [ESTIMATE / UNVERIFIED FALLBACK]:",
            "- Status: Real-time flight data unavailable (degraded fallback).",
            "- Note: Live flight schedules and fares could not be verified from upstream providers. No booking link or guaranteed availability is provided.",
        ]
        text = "\n".join(lines)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=text,
            source="fallback",
            degraded=True,
            status="FALLBACK",
            domain="flight",
            provider_id="fallback",
            provider_name="Flight Fallback Estimates",
            fetched_at=now_utc.isoformat(),
            expires_at=(now_utc + timedelta(seconds=3600)).isoformat(),
            is_stale=False,
            is_estimate=True,
        )


try:
    from services.flight_service.adapters.aviationstack_mcp import (
        AviationStackMCPAdapter,
    )

    _inst = FlightProvider()
    global_provider_registry.register(AviationStackMCPAdapter(_inst))
except Exception as _e:  # noqa: BLE001
    logger.debug("Registry auto-registration skipped for FlightProvider: %s", _e)
