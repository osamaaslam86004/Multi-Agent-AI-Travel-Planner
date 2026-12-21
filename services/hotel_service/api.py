"""Hotel Agent Service REST and Health Check API."""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.core.config import get_settings
from services.hotel_service.provider import HotelProvider

app = FastAPI(title="Hotel Agent Service", version="2.0.0")
provider = HotelProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness() -> Any:
    return {"status": "UP", "service": "hotel-agent-service"}


@app.get("/health/ready")
async def readiness() -> Any:
    r = await provider.get_redis()
    if r:
        await r.ping()
    db_ok = await db_health_check(service_name="hotel_service")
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


@app.get("/api/v1/hotels/search")
async def search(query: str, user: CurrentUser) -> Any:
    """Authenticated direct REST query for hotel data."""
    return await provider.search_hotels(query)
