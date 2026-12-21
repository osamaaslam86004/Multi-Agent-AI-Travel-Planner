"""
Flight Agent Service REST and Health Check API with Flight Intelligence Endpoints (Phase 5.1).
"""

from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.core.config import get_settings
from services.flight_service.intelligence import (
    assess_connection_risk,
    rank_and_filter_flights,
)
from services.flight_service.normalizer import (
    normalize_raw_flight_text,
)
from services.flight_service.provider import FlightProvider

app = FastAPI(title="Flight Agent Service", version="2.1.0")
provider = FlightProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


class FlightSearchQueryRequest(BaseModel):
    query: str
    departure_city: str | None = None
    destination: str | None = None
    dates: str | None = None
    passengers: int = Field(default=1, ge=1)


@app.get("/health/live")
def liveness() -> Any:
    return {"status": "UP", "service": "flight-agent-service"}


@app.get("/health/ready")
async def readiness() -> Any:
    r = await provider.get_redis()
    if r:
        await r.ping()
    db_ok = await db_health_check(service_name="flight_service")
    env = get_settings().app.environment.lower()
    if not db_ok and env in ("production", "staging"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database persistence layer unavailable (fail-closed)",
        )
    return {
        "status": "READY" if db_ok else "DEGRADED",
        "redis": "connected" if r else "disconnected",
        "database": "connected" if db_ok else "unavailable",
    }


@app.get("/api/v1/flights/search")
async def search(
    query: str,
    user: CurrentUser,
    departure_city: str | None = None,
    destination: str | None = None,
    dates: str | None = None,
) -> Any:
    """Authenticated direct REST query for flight data."""
    res = await provider.search_flights(
        query=query,
        departure_city=departure_city,
        destination=destination,
        dates=dates,
        tenant_id=user.tenant_id if hasattr(user, "tenant_id") else "default",
    )
    return res.model_dump()


@app.post("/api/v1/flights/intelligence/rank")
async def rank_flights(
    raw_text: str,
    user: CurrentUser,
    max_budget: Decimal | None = None,
    direct_only: bool = False,
) -> Any:
    """
    Flight Intelligence ranking endpoint. Normalizes flight search results,
    evaluates connection risks, and applies transparent preference ranking.
    """
    tenant = user.tenant_id if hasattr(user, "tenant_id") else "default"
    offers = normalize_raw_flight_text(raw_text, tenant_id=tenant)
    ranked, diag = rank_and_filter_flights(
        offers, max_budget=max_budget, direct_only=direct_only
    )
    risks = [assess_connection_risk(off).model_dump() for off in ranked]
    return {
        "ranked_offers": [off.model_dump() for off in ranked],
        "diagnostics": diag.model_dump(),
        "connection_risk_assessments": risks,
    }
