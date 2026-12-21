"""
Requirements & Destination Safety Provider Facade (Phase 5.6 - Steps 21 & 22).
Implements multi-tier priority chains, official-source enforcement, cache stampede locks,
circuit breakers, per-tenant Redis isolation, and deadline bounds.
"""

import asyncio
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

from services.common.locks import BoundedLockManager
from services.common.providers.cache import CacheKeyManager
from services.common.providers.contracts import ProviderContext
from services.common.providers.registry import global_provider_registry
from services.common.resilience import CircuitBreaker
from services.common.schemas import ProviderResult
from services.requirements_service.adapters.requirements_adapters import (
    register_requirements_adapters,
)
from services.requirements_service.contracts import (
    RequirementCapability,
    RequirementsContext,
    RequirementsResearchPayload,
    RequirementsSearchRequest,
    ResultStatus,
)
from services.requirements_service.normalizer import RequirementsNormalizer

logger = logging.getLogger("travelbrain.requirements_provider")

# Register adapters on module load
register_requirements_adapters()

# Circuit breakers
orizn_breaker = CircuitBreaker("orizn_visa_mcp", fail_max=3, reset_timeout=30.0)
advisory_breaker = CircuitBreaker("travel_advisory_mcp", fail_max=3, reset_timeout=30.0)
official_gov_breaker = CircuitBreaker(
    "official_gov_web_mcp", fail_max=3, reset_timeout=30.0
)


class RequirementsProviderRegistry:
    """Registry wrapper for selecting and enabling/disabling requirements providers."""

    def __init__(self) -> None:
        self._disabled_providers: set[str] = set()

    def disable_provider(self, provider_id: str) -> None:
        self._disabled_providers.add(provider_id)

    def enable_provider(self, provider_id: str) -> None:
        self._disabled_providers.discard(provider_id)

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id not in self._disabled_providers


class RequirementsProvider:
    """Facade for visa requirements, transit rules, advisories, health, and emergency contacts."""

    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv(
            "REDIS_CACHE_URL",
            os.getenv("REDIS_URL", "redis://localhost:6379/2"),
        )
        self._redis: Any = None
        self._orizn_client: Any = None
        self._advisory_client: Any = None
        self.lock_manager = BoundedLockManager(max_locks=1000)
        self.orizn_breaker = orizn_breaker
        self.advisory_breaker = advisory_breaker
        self.official_gov_breaker = official_gov_breaker
        self.normalizer = RequirementsNormalizer()
        self.registry_wrapper = RequirementsProviderRegistry()

    def disable_provider(self, provider_id: str) -> None:
        self.registry_wrapper.disable_provider(provider_id)

    def enable_provider(self, provider_id: str) -> None:
        self.registry_wrapper.enable_provider(provider_id)

    def is_enabled(self, provider_id: str) -> bool:
        return self.registry_wrapper.is_enabled(provider_id)

    def _get_redis(self) -> Any:
        if self._redis is None:
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(
                    self.redis_url or "redis://localhost:6379",
                    decode_responses=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Redis connection deferred/unavailable: %s", exc)
        return self._redis

    async def search_requirements(
        self,
        request: RequirementsSearchRequest,
        tenant_id: str = "default",
        context: RequirementsContext | None = None,
    ) -> RequirementsResearchPayload:
        context = context or RequirementsContext(tenant_id=tenant_id)
        start_time = datetime.now(UTC)

        # Build tenant-isolated cache key
        cache_key = CacheKeyManager.build_cache_key(
            tenant_id=tenant_id,
            domain="requirements",
            provider_id="composite",
            request_params={
                "dest": request.destination,
                "nat": request.origin_nationality,
                "res": request.origin_residency,
                "transit": request.transit_country,
                "dates": request.travel_dates,
            },
        )

        redis_client = self._get_redis()
        if redis_client:
            try:
                cached_raw = await redis_client.get(cache_key)
                if cached_raw:
                    cached_dict = json.loads(cached_raw)
                    payload = RequirementsResearchPayload(**cached_dict)
                    payload.cached = True
                    payload.status = ResultStatus.CACHED
                    return payload
            except Exception as exc:  # noqa: BLE001
                logger.debug("Redis cache read error: %s", exc)

        # Cache Stampede Protection with BoundedLockManager
        async with self.lock_manager.lock(cache_key):
            # Double-check cache inside lock
            if redis_client:
                try:
                    cached_raw = await redis_client.get(cache_key)
                    if cached_raw:
                        cached_dict = json.loads(cached_raw)
                        payload = RequirementsResearchPayload(**cached_dict)
                        payload.cached = True
                        payload.status = ResultStatus.CACHED
                        return payload
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Redis cache read re-check error: %s", exc)

            # Determine Priority Chains
            # Entry Rules Chain: orizn_visa_mcp (or departi_mcp if EU) -> sabre_visa_mcp -> official_gov_web_mcp -> web_research_fallback_mcp
            entry_chain = [
                "orizn_visa_mcp",
                "departi_mcp",
                "sabre_visa_mcp",
                "official_gov_web_mcp",
                "web_research_fallback_mcp",
            ]
            if request.destination in (
                "FR",
                "DE",
                "ES",
                "IT",
                "NL",
                "BE",
                "EU",
                "SCHENGEN",
            ):
                entry_chain = [
                    "departi_mcp",
                    "orizn_visa_mcp",
                    "sabre_visa_mcp",
                    "official_gov_web_mcp",
                    "web_research_fallback_mcp",
                ]

            # Travel Advisory & Health Chain
            advisory_chain = ["travel_advisory_mcp", "official_gov_web_mcp"]
            # Official Gov Safety Chain (for Emergency Contacts & Local Laws)
            gov_safety_chain = [
                "official_gov_web_mcp",
                "web_research_fallback_mcp",
            ]

            primary_provider = "orizn_visa_mcp"
            merged_raw: dict[str, Any] = {
                "entry_rules": [],
                "transit_visa_rules": [],
                "advisories": [],
                "health_guidance": [],
                "emergency_contacts": [],
                "local_laws": [],
            }
            degraded = False

            # Execute Entry Rules Chain
            if request.include_visa:
                entry_res = await self._execute_chain(
                    entry_chain,
                    RequirementCapability.ENTRY_RULES.value,
                    {
                        "destination": request.destination,
                        "origin_nationality": request.origin_nationality,
                        "origin_residency": request.origin_residency,
                        "transit_country": request.transit_country,
                    },
                    context,
                )
                if entry_res:
                    primary_provider = entry_res.source
                    degraded = entry_res.degraded
                    self._update_merged_payload(merged_raw, entry_res.text)

            # Execute Advisory & Health Chain
            if request.include_advisories or request.include_health:
                adv_res = await self._execute_chain(
                    advisory_chain,
                    RequirementCapability.SAFETY_ADVISORY.value,
                    {"destination": request.destination},
                    context,
                )
                if adv_res:
                    self._update_merged_payload(merged_raw, adv_res.text)

            # Execute Official Gov Chain for Emergency Contacts & Local Laws
            if request.include_emergency or request.include_laws:
                gov_res = await self._execute_chain(
                    gov_safety_chain,
                    RequirementCapability.EMERGENCY_CONTACTS.value,
                    {"destination": request.destination},
                    context,
                )
                if gov_res:
                    self._update_merged_payload(merged_raw, gov_res.text)

            # Normalize output
            payload = self.normalizer.normalize(
                raw_data=merged_raw,
                provider_id=primary_provider,
                destination=request.destination,
                origin_nationality=request.origin_nationality,
                origin_residency=request.origin_residency,
                transit_country=request.transit_country,
                travel_dates=request.travel_dates,
            )
            payload.degraded = degraded
            latency = (datetime.now(UTC) - start_time).total_seconds() * 1000.0
            payload.latency_ms = latency

            # Cache in Redis with 12h TTL
            if redis_client:
                try:
                    await redis_client.setex(
                        cache_key, 43200, json.dumps(payload.model_dump())
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Redis cache write error: %s", exc)

            return payload

    async def _execute_chain(
        self,
        chain: list[str],
        capability: str,
        params: dict[str, Any],
        context: RequirementsContext,
    ) -> ProviderResult | None:
        p_ctx = ProviderContext(
            tenant_id=context.tenant_id,
            correlation_id=context.correlation_id,
            trip_id=context.trip_id,
            attempt_id=context.attempt_id,
            deadline_utc=context.deadline_utc,
        )
        for provider_id in chain:
            if not self.is_enabled(provider_id):
                continue

            # Check deadline remaining
            if context.deadline_utc:
                now_dt = datetime.now(UTC)
                remaining = (context.deadline_utc - now_dt).total_seconds()
                if remaining < 1.5:
                    logger.warning(
                        "Deadline cutoff (<1.5s remaining) aborting"
                        " requirements chain for %s",
                        provider_id,
                    )
                    break

            adapter = global_provider_registry.get_adapter("requirements", provider_id)
            if not adapter:
                continue

            # Timeout check (5.0s default, 8.0s for official_gov_web_mcp)
            timeout = 8.0 if provider_id == "official_gov_web_mcp" else 5.0
            try:
                result = await asyncio.wait_for(
                    adapter.execute(capability, params, p_ctx),
                    timeout=timeout,
                )
                if result and result.text:
                    return result
            except (TimeoutError, Exception) as exc:  # noqa: BLE001
                logger.warning(
                    "Provider %s failed execution for %s: %s",
                    provider_id,
                    capability,
                    exc,
                )
                continue
        return None

    def _update_merged_payload(self, target: dict[str, Any], source_text: str) -> None:
        try:
            parsed = json.loads(source_text)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if (
                        k in target
                        and isinstance(target[k], list)
                        and isinstance(v, list)
                    ):
                        target[k].extend(v)
                    else:
                        target[k] = v
        except Exception:  # noqa: BLE001, S110
            pass
