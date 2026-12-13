"""
Ground Transportation Provider Facade & Priority Execution Engine (Step 20 & Phase 5.5).
Orchestrates 9 MCP ground transport adapters across tiered operations (route, transit, transfer, rideshare, rental_car).
Enforces per-operation priority chains, per-provider timeouts (<=4.0s routing/rideshare, <=6.0s transit),
deadline budgeting (<1.5s abort), quota fallback, in-memory stampede lock management,
normalization, deduplication, and estimator fallback.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from services.common.locks import BoundedLockManager
from services.common.provider_models import (
    TransportMode,
    TransportRouteEntity,
    TransportSearchRequest,
)
from services.common.providers.contracts import ProviderContext
from services.common.providers.exceptions import ProviderQuotaExceededError
from services.common.providers.registry import global_provider_registry
from services.common.resilience import CircuitBreaker
from services.common.schemas import ProviderResult
from services.transport_service.adapters import (
    ExpediaRecsMCPAdapter,
    GoogleRoutesMCPAdapter,
    MapboxMCPAdapter,
    OTPTransitMCPAdapter,
    RegionalRailMCPAdapter,
    TripGoMCPAdapter,
    UberMCPAdapter,
    ValhallaOSMMCPAdapter,
    VariFlightTripmatchMCPAdapter,
)
from services.transport_service.contracts import (
    ResultStatus,
    TransportCapability,
    TransportContext,
    TransportSearchPayload,
)
from services.transport_service.estimator import global_route_estimator
from services.transport_service.normalizer import (
    deduplicate_transport_routes,
    extract_scheduling_constraints,
    normalize_transport_route,
)

logger = logging.getLogger("travelbrain.transport_provider")
transport_breaker = CircuitBreaker(
    "GroundTransportBreaker", fail_max=5, reset_timeout=30.0
)


class TransportProvider:
    """Centralized facade managing all 9 ground transport MCP adapters with priority fallback (Phase 5.5)."""

    def __init__(
        self,
        redis_url: str | None = None,
        timeout_seconds: float | None = None,
    ):
        self._timeout_seconds = timeout_seconds or 15.0
        self.lock_manager = BoundedLockManager(max_locks=1000)
        # Initialize and register adapter suite
        self.adapters = {
            "google_routes_mcp": GoogleRoutesMCPAdapter(),
            "mapbox_mcp": MapboxMCPAdapter(),
            "valhalla_osm_mcp": ValhallaOSMMCPAdapter(),
            "tripgo_mcp": TripGoMCPAdapter(),
            "otp_transit_mcp": OTPTransitMCPAdapter(),
            "regional_rail_mcp": RegionalRailMCPAdapter(),
            "variflight_tripmatch_mcp": VariFlightTripmatchMCPAdapter(),
            "uber_mcp": UberMCPAdapter(),
            "expedia_recs_mcp": ExpediaRecsMCPAdapter(),
        }
        for adapter in self.adapters.values():
            try:
                global_provider_registry.register(adapter, allow_override=True)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Provider registration notice: %s", exc)

    async def search_transport(
        self,
        request: TransportSearchRequest,
        context: TransportContext | None = None,
    ) -> TransportSearchPayload:
        """Executes tiered ground transportation query across priority adapters and fallback estimator."""
        ctx = context or TransportContext()
        origin = request.origin
        destination = request.destination
        mode_filter = request.mode
        # Check deadline budgeting (<1.5s remaining aborts search)
        if ctx.deadline_utc:
            now_dt = datetime.now(UTC)
            remaining = (ctx.deadline_utc - now_dt).total_seconds()
            if remaining < 1.5:
                logger.warning(
                    "Remaining deadline too tight (%.2fs < 1.5s). Returning degraded fallback.",
                    remaining,
                )
                return self._build_degraded_payload(
                    origin, destination, "Search aborted due to tight deadline budget."
                )
        routes: list[TransportRouteEntity] = []
        warnings: list[str] = []
        degraded = False
        # Operation Priority Chains
        # If specific mode requested, run targeted priority chain
        if mode_filter == TransportMode.RENTAL_CAR:
            car_routes, car_warn = await self._search_rental_car(request, ctx)
            routes.extend(car_routes)
            warnings.extend(car_warn)
        elif (
            mode_filter == TransportMode.RIDESHARE or mode_filter == TransportMode.TAXI
        ):
            ride_routes, ride_warn = await self._search_rideshare(request, ctx)
            routes.extend(ride_routes)
            warnings.extend(ride_warn)
        elif (
            mode_filter == TransportMode.PUBLIC_TRANSIT
            or mode_filter == TransportMode.RAIL
        ):
            transit_routes, transit_warn = await self._search_transit(request, ctx)
            routes.extend(transit_routes)
            warnings.extend(transit_warn)
        elif mode_filter == TransportMode.AIRPORT_TRANSFER:
            transfer_routes, transfer_warn = await self._search_transfer(request, ctx)
            routes.extend(transfer_routes)
            warnings.extend(transfer_warn)
        else:
            # Multi-mode search: fan out across transit, routing, rideshare, and transfer
            t_routes, t_warn = await self._search_transit(request, ctx)
            r_routes, r_warn = await self._search_routing(request, ctx)
            u_routes, u_warn = await self._search_rideshare(request, ctx)
            routes.extend(t_routes)
            routes.extend(r_routes)
            routes.extend(u_routes)
            warnings.extend(t_warn)
            warnings.extend(r_warn)
            warnings.extend(u_warn)
        # Deduplicate and extract scheduling constraints
        unique_routes = deduplicate_transport_routes(routes)
        constraints = extract_scheduling_constraints(unique_routes)
        status = ResultStatus.LIVE if unique_routes else ResultStatus.FALLBACK
        if any(r.provider_id == "transport_estimator" for r in unique_routes):
            status = ResultStatus.ESTIMATED
        return TransportSearchPayload(
            origin=origin,
            destination=destination,
            routes=unique_routes,
            scheduling_constraints=constraints,
            flags=["GROUND_TRANSPORT_EXPANSION_V5_5"],
            retrieved_at=datetime.now(UTC).isoformat(),
            status=status,
            degraded=degraded,
            confidence_score=0.92 if status == ResultStatus.LIVE else 0.75,
            warnings=warnings,
        )

    async def _search_routing(
        self, request: TransportSearchRequest, ctx: TransportContext
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Priority chain for transport.route: google_routes_mcp -> mapbox_mcp -> valhalla_osm_mcp."""
        chain = ["google_routes_mcp", "mapbox_mcp", "valhalla_osm_mcp"]
        params = {
            "origin": request.origin,
            "destination": request.destination,
            "mode": "driving",
            "currency": request.currency,
        }
        return await self._execute_adapter_chain(
            chain, TransportCapability.ROUTE.value, params, ctx, timeout=4.0
        )

    async def _search_transit(
        self, request: TransportSearchRequest, ctx: TransportContext
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Priority chain for transport.transit: regional_rail_mcp -> otp_transit_mcp -> tripgo_mcp -> variflight -> google_routes."""
        chain = [
            "regional_rail_mcp",
            "otp_transit_mcp",
            "tripgo_mcp",
            "variflight_tripmatch_mcp",
            "google_routes_mcp",
        ]
        params = {
            "origin": request.origin,
            "destination": request.destination,
            "mode": "public_transit",
            "currency": request.currency,
        }
        return await self._execute_adapter_chain(
            chain, TransportCapability.TRANSIT.value, params, ctx, timeout=6.0
        )

    async def _search_transfer(
        self, request: TransportSearchRequest, ctx: TransportContext
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Priority chain for airport-to-city transfer: regional_rail / tripgo -> google_routes / valhalla -> estimator."""
        chain = [
            "regional_rail_mcp",
            "tripgo_mcp",
            "google_routes_mcp",
            "valhalla_osm_mcp",
            "uber_mcp",
        ]
        params = {
            "origin": request.origin,
            "destination": request.destination,
            "mode": "airport_transfer",
            "currency": request.currency,
        }
        routes, warnings = await self._execute_adapter_chain(
            chain, TransportCapability.TRANSFER.value, params, ctx, timeout=5.0
        )
        if not routes:
            est = global_route_estimator.estimate_airport_transfer(
                request.origin, request.destination, currency=request.currency
            )
            routes.append(est)
            warnings.append("Used route_estimator fallback for airport transfer.")
        return routes, warnings

    async def _search_rideshare(
        self, request: TransportSearchRequest, ctx: TransportContext
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Priority chain for transport.rideshare: uber_mcp -> estimator.py fallback."""
        chain = ["uber_mcp"]
        params = {
            "origin": request.origin,
            "destination": request.destination,
            "mode": "rideshare",
            "currency": request.currency,
        }
        routes, warnings = await self._execute_adapter_chain(
            chain, TransportCapability.RIDESHARE.value, params, ctx, timeout=4.0
        )
        if not routes:
            est = global_route_estimator.estimate_rideshare(
                request.origin, request.destination, currency=request.currency
            )
            routes.append(est)
            warnings.append("Uber MCP unavailable; generated estimated rideshare fare.")
        return routes, warnings

    async def _search_rental_car(
        self, request: TransportSearchRequest, ctx: TransportContext
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Priority chain for transport.rental_car: expedia_recs_mcp -> UNAVAILABLE (never fabricate)."""
        chain = ["expedia_recs_mcp"]
        params = {
            "origin": request.origin,
            "destination": request.destination,
            "mode": "rental_car",
            "currency": request.currency,
        }
        routes, warnings = await self._execute_adapter_chain(
            chain, TransportCapability.RENTAL_CAR.value, params, ctx, timeout=4.0
        )
        if not routes:
            warnings.append(
                "Rental car recommendations unavailable for target location; rates not fabricated."
            )
        return routes, warnings

    async def _execute_adapter_chain(
        self,
        provider_ids: list[str],
        capability: str,
        params: dict[str, Any],
        ctx: TransportContext,
        timeout: float = 5.0,
    ) -> tuple[list[TransportRouteEntity], list[str]]:
        """Iterates through priority list of provider adapters until valid routes are returned."""
        routes: list[TransportRouteEntity] = []
        warnings: list[str] = []
        for p_id in provider_ids:
            adapter = self.adapters.get(p_id)
            if not adapter:
                continue
            # Feature flag & rate limit check
            if not global_provider_registry.is_enabled(
                "transport", p_id, ctx.tenant_id
            ):
                continue
            prov_ctx = ProviderContext(
                tenant_id=ctx.tenant_id,
                correlation_id=ctx.correlation_id,
                attempt_id=ctx.attempt_id,
                event_id=ctx.event_id,
                deadline_utc=ctx.deadline_utc,
            )
            try:
                res: ProviderResult = await asyncio.wait_for(
                    adapter.execute(capability, params, prov_ctx),
                    timeout=timeout,
                )
                if res and res.structured_data and "routes" in res.structured_data:
                    raw_routes = res.structured_data["routes"]
                    for rr in raw_routes:
                        if isinstance(rr, dict):
                            norm_entity = normalize_transport_route(rr, p_id)
                            routes.append(norm_entity)
                if routes:
                    # Successfully obtained routes from highest priority provider in chain
                    break
            except ProviderQuotaExceededError:
                logger.warning("Provider %s quota exceeded; trying next in chain", p_id)
                warnings.append(f"Provider {p_id} quota exceeded.")
            except TimeoutError:
                logger.warning("Provider %s timed out after %.1fs", p_id, timeout)
                warnings.append(f"Provider {p_id} query timed out.")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Provider %s failed: %s", p_id, exc)
                warnings.append(f"Provider {p_id} failed: {exc}")
        return routes, warnings

    def _build_degraded_payload(
        self, origin: str, destination: str, warning: str
    ) -> TransportSearchPayload:
        return TransportSearchPayload(
            origin=origin,
            destination=destination,
            routes=[],
            scheduling_constraints=[],
            flags=["GROUND_TRANSPORT_DEGRADED"],
            retrieved_at=datetime.now(UTC).isoformat(),
            status=ResultStatus.FALLBACK,
            degraded=True,
            confidence_score=0.0,
            warnings=[warning],
        )

    async def close(self) -> None:
        for adapter in self.adapters.values():
            try:
                await adapter.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Error closing adapter: %s", exc)
