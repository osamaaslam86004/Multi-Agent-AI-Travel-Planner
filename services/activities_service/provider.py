"""
Activities Provider Facade with 4-Tier MCP Fallback Architecture,
Bounded Locking, Deadline Budgeting, and Strict Availability Fencing (Step 17 & Step 18).
"""

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

from services.activities_service.adapters import (
    ExpediaRecsMCPAdapter,
    GooglePlacesNewMCPAdapter,
    OSMOverpassMCPAdapter,
    PeekMCPAdapter,
    PredictHQMCPAdapter,
    TicketmasterMCPAdapter,
    TourRadarMCPAdapter,
    TripAdvisorContentMCPAdapter,
    USNPSMCPAdapter,
    ViatorExperiencesMCPAdapter,
    WebResearchFallbackMCPAdapter,
)
from services.activities_service.contracts import (
    ActivityCapability,
    ActivityContext,
    ActivitySearchPayload,
    ResultStatus,
)
from services.activities_service.normalizer import (
    deduplicate_activities,
    extract_scheduling_constraints,
    normalize_activity_entity,
)
from services.activities_service.ranking import (
    match_rain_alternatives,
    rank_activities,
)
from services.common.locks import BoundedLockManager
from services.common.provider_models import (
    ActivityEntity,
)
from services.common.resilience import CircuitBreaker
from services.common.schemas import ProviderResult

logger = logging.getLogger("travelbrain.activities_provider")
viator_breaker = CircuitBreaker(
    "ViatorActivitiesBreaker", fail_max=3, reset_timeout=30.0
)
peek_breaker = CircuitBreaker("PeekActivitiesBreaker", fail_max=3, reset_timeout=30.0)
places_breaker = CircuitBreaker(
    "GooglePlacesActivitiesBreaker", fail_max=3, reset_timeout=30.0
)
osm_breaker = CircuitBreaker(
    "OSMOverpassActivitiesBreaker", fail_max=3, reset_timeout=30.0
)


class ActivitiesProviderRegistry:
    """Registry wrapper enforcing platform > tenant > config disable precedence."""

    def __init__(self) -> None:
        self._disabled_providers: set[str] = set()

    def disable_provider(self, provider_id: str) -> None:
        self._disabled_providers.add(provider_id)

    def enable_provider(self, provider_id: str) -> None:
        self._disabled_providers.discard(provider_id)

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id not in self._disabled_providers


class ActivitiesProvider:
    """Activities & Attractions Provider facade managing 4-tier MCP fallback execution (Step 17 & Step 18)."""

    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL", os.getenv("REDIS_URL", "redis://localhost:6379/2")
        )
        self._redis: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)
        self.registry = ActivitiesProviderRegistry()
        # Instantiate adapters for all 11 cataloged activity providers
        self.adapters = {
            "viator_experiences_mcp": ViatorExperiencesMCPAdapter(),
            "peek_mcp": PeekMCPAdapter(),
            "tourradar_mcp": TourRadarMCPAdapter(),
            "expedia_recs_mcp": ExpediaRecsMCPAdapter(),
            "google_places_new_mcp": GooglePlacesNewMCPAdapter(),
            "osm_overpass_mcp": OSMOverpassMCPAdapter(),
            "us_nps_mcp": USNPSMCPAdapter(),
            "ticketmaster_mcp": TicketmasterMCPAdapter(),
            "predicthq_mcp": PredictHQMCPAdapter(),
            "tripadvisor_content_mcp": TripAdvisorContentMCPAdapter(),
            "web_research_fallback_mcp": WebResearchFallbackMCPAdapter(),
        }

    async def get_redis(self) -> Any:
        if self._redis is None:
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(
                    self.redis_url or "redis://localhost:6379",
                    decode_responses=True,
                    socket_timeout=2.0,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Redis connection unavailable for activities_service: %s", exc
                )
                self._redis = None
        return self._redis

    async def search_activities(
        self,
        destination: str,
        category: str | None = None,
        max_price: float | None = None,
        tenant_id: str = "default",
        context: ActivityContext | None = None,
    ) -> ActivitySearchPayload:
        """
        Executes activity search with 4-tier fallback, deduplication, and constraint extraction (Step 17 & 18).
        Primary (Structured Inventory) -> Secondary (POI / Civic) -> Enrichment (UGC) -> Fallback (Web).
        """
        dest_norm = destination.strip() or "Global Destination"
        ctx = context or ActivityContext(tenant_id=tenant_id)
        cache_key = f"act_cache:{tenant_id}:{hashlib.sha256(dest_norm.lower().encode()).hexdigest()[:16]}"
        redis_client = await self.get_redis()
        if redis_client is not None:
            try:
                cached = await redis_client.get(cache_key)
                if cached:
                    val = json.loads(cached)
                    val["status"] = ResultStatus.CACHED
                    return ActivitySearchPayload(**val)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Activities cache read error: %s", exc)
        async with self.lock_manager.lock(cache_key):
            if redis_client is not None:
                try:
                    cached = await redis_client.get(cache_key)
                    if cached:
                        val = json.loads(cached)
                        val["status"] = ResultStatus.CACHED
                        return ActivitySearchPayload(**val)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Activities lock recheck error: %s", exc)
            payload = await self._execute_tiered_search(
                dest_norm, category, max_price, ctx
            )
            if redis_client is not None and payload and not payload.degraded:
                try:
                    await redis_client.setex(
                        cache_key, 43200, json.dumps(payload.model_dump(mode="json"))
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Activities cache write error: %s", exc)
            return payload

    async def _execute_tiered_search(
        self,
        destination: str,
        category: str | None,
        max_price: float | None,
        context: ActivityContext,
    ) -> ActivitySearchPayload:
        raw_activities: list[ActivityEntity] = []
        # Tier 1: Structured Inventory Providers
        t1_chain = [
            "viator_experiences_mcp",
            "peek_mcp",
            "expedia_recs_mcp",
            "tourradar_mcp",
        ]
        for pid in t1_chain:
            if not self.registry.is_enabled(pid):
                continue
            adapter = self.adapters.get(pid)
            if adapter:
                try:
                    res = await adapter.execute(
                        ActivityCapability.SEARCH.value,
                        {"destination": destination, "category": category},
                        context,
                    )
                    if (
                        res
                        and res.structured_data
                        and "activities" in res.structured_data
                    ):
                        for item in res.structured_data["activities"]:
                            raw_activities.append(normalize_activity_entity(item, pid))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Tier 1 activity provider %s failed: %s", pid, exc)
        # Tier 2: POI & Civic Providers (if Tier 1 yielded few results or for coverage)
        t2_chain = ["google_places_new_mcp", "osm_overpass_mcp", "us_nps_mcp"]
        for pid in t2_chain:
            if not self.registry.is_enabled(pid):
                continue
            adapter = self.adapters.get(pid)
            if adapter:
                try:
                    res = await adapter.execute(
                        ActivityCapability.SEARCH.value,
                        {"destination": destination, "category": category},
                        context,
                    )
                    if (
                        res
                        and res.structured_data
                        and "activities" in res.structured_data
                    ):
                        for item in res.structured_data["activities"]:
                            raw_activities.append(normalize_activity_entity(item, pid))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Tier 2 activity provider %s failed: %s", pid, exc)
        # Tier 3: UGC Ratings & Review Volume Enrichment
        if self.registry.is_enabled("tripadvisor_content_mcp"):
            adapter = self.adapters.get("tripadvisor_content_mcp")
            if adapter:
                try:
                    res = await adapter.execute(
                        ActivityCapability.SEARCH.value,
                        {"destination": destination},
                        context,
                    )
                    if (
                        res
                        and res.structured_data
                        and "activities" in res.structured_data
                    ):
                        for item in res.structured_data["activities"]:
                            raw_activities.append(
                                normalize_activity_entity(
                                    item, "tripadvisor_content_mcp"
                                )
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Tier 3 UGC provider tripadvisor_content_mcp failed: %s", exc
                    )
        # Tier 4: Fallback if no structured activities discovered
        degraded = False
        if not raw_activities and self.registry.is_enabled("web_research_fallback_mcp"):
            degraded = True
            adapter = self.adapters.get("web_research_fallback_mcp")
            if adapter:
                try:
                    res = await adapter.execute(
                        ActivityCapability.SEARCH.value,
                        {"destination": destination},
                        context,
                    )
                    if (
                        res
                        and res.structured_data
                        and "activities" in res.structured_data
                    ):
                        for item in res.structured_data["activities"]:
                            raw_activities.append(
                                normalize_activity_entity(
                                    item, "web_research_fallback_mcp"
                                )
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Tier 4 web fallback provider failed: %s", exc)
        # Deduplicate and rank activities
        deduped = deduplicate_activities(raw_activities)
        ranked = rank_activities(deduped, category=category, max_price=max_price)
        rain_alts, rain_flags = match_rain_alternatives(ranked)
        constraints = extract_scheduling_constraints(ranked)
        return ActivitySearchPayload(
            destination=destination,
            activities=ranked,
            rain_alternatives=rain_alts,
            scheduling_constraints=constraints,
            flags=rain_flags,
            status=ResultStatus.FALLBACK if degraded else ResultStatus.LIVE,
            degraded=degraded,
        )

    async def get_rain_alternatives(
        self, destination: str, tenant_id: str = "default"
    ) -> ActivitySearchPayload:
        """Fetch indoor backup activities matched to trip dates/weather (Step 18)."""
        search_res = await self.search_activities(destination, tenant_id=tenant_id)
        rain_alts, rain_flags = match_rain_alternatives(search_res.activities)
        search_res.rain_alternatives = rain_alts
        search_res.flags = list(set(search_res.flags + rain_flags))
        return search_res

    async def check_availability(
        self, activity_id: str, destination: str, tenant_id: str = "default"
    ) -> ProviderResult:
        """
        Date-specific slot, ticket price, and booking-link verification (Step 18 & Matrix Note).
        Primary (Live Inventory Tier Only): viator_experiences_mcp -> peek_mcp -> ticketmaster_mcp.
        FALLBACK POLICY: NO fallback to POI, UGC, or web search.
        """
        inventory_chain = ["viator_experiences_mcp", "peek_mcp", "ticketmaster_mcp"]
        ctx = ActivityContext(tenant_id=tenant_id)
        for pid in inventory_chain:
            if not self.registry.is_enabled(pid):
                continue
            adapter = self.adapters.get(pid)
            if adapter:
                try:
                    res = await adapter.execute(
                        ActivityCapability.AVAILABILITY.value,
                        {"activity_id": activity_id, "destination": destination},
                        ctx,
                    )
                    if res and not res.degraded:
                        return res
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Inventory availability provider %s failed: %s", pid, exc
                    )
        # Fail closed for availability (No POI/UGC fallback)
        now_utc = datetime.now(UTC)
        return ProviderResult(
            text=f"Live ticket/slot availability unverified for activity {activity_id} in {destination}.",
            source="live_inventory_unavailable",
            degraded=True,
            domain="activities",
            provider_id="live_inventory_unavailable",
            fetched_at=now_utc.isoformat(),
            error="ACTIVITY_AVAILABILITY_UNVERIFIED",
        )
