"""
Ground Transportation Service REST and Health Check API (Step 19 & Step 20).
Exposes internal diagnostic, health, and authenticated search endpoints for ground transport.
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.common.provider_models import TransportSearchRequest
from services.core.config import get_settings
from services.transport_service.contracts import (
    TransportContext,
    TransportSearchPayload,
)
from services.transport_service.provider import TransportProvider

app = FastAPI(title="Ground Transportation Agent Service", version="2.0.0")
provider = TransportProvider()

CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness() -> dict[str, str]:
    return {"status": "UP", "service": "transport-agent-service"}


@app.get("/health/ready")
async def readiness() -> dict[str, Any]:
    db_ok = await db_health_check(service_name="transport_service")
    env = get_settings().app.environment.lower()
    if not db_ok and env in ("production", "staging"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database persistence layer unavailable (fail-closed)",
        )
    return {
        "status": "READY" if db_ok else "DEGRADED",
        "database": "connected" if db_ok else "unavailable",
        "providers_loaded": len(provider.adapters),
    }


@app.post("/api/v1/transport/search", response_model=TransportSearchPayload)
async def search_transport(
    request: TransportSearchRequest, user: CurrentUser
) -> TransportSearchPayload:
    """Authenticated REST request for ground transport routing and fare search (Step 19 & 20)."""
    tenant_id = getattr(user, "tenant_id", "default")
    ctx = TransportContext(tenant_id=tenant_id)
    return await provider.search_transport(request, ctx)
