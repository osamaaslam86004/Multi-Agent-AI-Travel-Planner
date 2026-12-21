"""
Activities & Attractions Service REST and Health Check API (Step 17 & Step 18).
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status

from services.activities_service.contracts import ActivitySearchPayload
from services.activities_service.provider import ActivitiesProvider
from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.common.provider_models import ActivitySearchRequest
from services.core.config import get_settings

app = FastAPI(title="Activities & Attractions Agent Service", version="2.0.0")
provider = ActivitiesProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness():
    return {"status": "UP", "service": "activities-agent-service"}


@app.get("/health/ready")
async def readiness():
    r = await provider.get_redis()
    if r:
        try:
            await r.ping()
        except Exception:  # noqa: BLE001
            r = None
    db_ok = await db_health_check(service_name="activities_service")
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


@app.post("/api/v1/activities/search", response_model=ActivitySearchPayload)
async def search_activities(request: ActivitySearchRequest, user: CurrentUser) -> Any:
    """Authenticated REST request for activities search and discovery (Step 17)."""
    tenant_id = getattr(user, "tenant_id", "default")
    max_p = float(request.max_price) if request.max_price is not None else None
    return await provider.search_activities(
        destination=request.destination,
        category=request.category,
        max_price=max_p,
        tenant_id=tenant_id,
    )


@app.post("/api/v1/activities/rain-alternatives", response_model=ActivitySearchPayload)
async def get_rain_alternatives(
    request: ActivitySearchRequest, user: CurrentUser
) -> Any:
    """Authenticated REST request for indoor rain backup activities (Step 18)."""
    tenant_id = getattr(user, "tenant_id", "default")
    return await provider.get_rain_alternatives(
        destination=request.destination, tenant_id=tenant_id
    )


@app.get("/api/v1/activities/availability")
async def check_availability(
    activity_id: str, destination: str, user: CurrentUser
) -> dict[str, Any]:
    """Authenticated REST request for date-specific live inventory & ticket availability check (Step 18)."""
    tenant_id = getattr(user, "tenant_id", "default")
    res = await provider.check_availability(
        activity_id=activity_id, destination=destination, tenant_id=tenant_id
    )
    return res.model_dump()
