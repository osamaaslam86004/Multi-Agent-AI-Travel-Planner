"""Flight Agent Service REST and Health Check API."""

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, status

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.core.config import get_settings
from services.flight_service.provider import FlightProvider

app = FastAPI(title="Flight Agent Service", version="2.0.0")
provider = FlightProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness():
    return {"status": "UP", "service": "flight-agent-service"}


@app.get("/health/ready")
async def readiness():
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
async def search(query: str, user: CurrentUser):
    """Authenticated direct REST query for flight data."""
    return await provider.search_flights(query)
