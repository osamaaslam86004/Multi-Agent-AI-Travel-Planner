"""
Destination Research Service REST and Health Check API (Step 15 & Step 16).
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.common.provider_models import DestinationSearchRequest
from services.core.config import get_settings
from services.destination_service.normalizer import parse_raw_destination_text
from services.destination_service.provider import DestinationProvider

app = FastAPI(title="Destination Research Agent Service", version="2.0.0")
provider = DestinationProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness():
    return {"status": "UP", "service": "destination-agent-service"}


@app.get("/health/ready")
async def readiness():
    r = await provider.get_redis()
    if r:
        try:
            await r.ping()
        except Exception:  # noqa: BLE001
            r = None
    db_ok = await db_health_check(service_name="destination_service")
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


@app.post("/api/v1/destination/research")
async def research(request: DestinationSearchRequest, user: CurrentUser) -> Any:
    """Authenticated REST request for destination research intelligence (Step 15)."""
    tenant_id = getattr(user, "tenant_id", "default")
    prov_result = await provider.research_destination(
        destination=request.destination, tenant_id=tenant_id
    )
    parsed = parse_raw_destination_text(
        raw_text=prov_result.text,
        destination=request.destination,
        provider_id=prov_result.provider_id or "unknown",
        is_search_snippet=prov_result.is_estimate,
    )
    return parsed
