"""
Travel Requirements & Destination Safety Service REST API (Phase 5.6 - Step 21).
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import db_health_check
from services.common.provider_models import RequirementsSearchRequest
from services.core.config import get_settings
from services.requirements_service.contracts import RequirementsResearchPayload
from services.requirements_service.provider import RequirementsProvider

app = FastAPI(title="Travel Requirements & Safety Agent Service", version="2.0.0")
provider = RequirementsProvider()
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


@app.get("/health/live")
def liveness() -> Any:
    return {"status": "UP", "service": "requirements-agent-service"}


@app.get("/health/ready")
async def readiness() -> Any:
    r = provider._get_redis()
    if r:
        try:
            await r.ping()
        except Exception:  # noqa: BLE001
            r = None
    db_ok = await db_health_check(service_name="requirements_service")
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


@app.post("/api/v1/requirements/search", response_model=RequirementsResearchPayload)
async def search_requirements(
    request: RequirementsSearchRequest, user: CurrentUser
) -> Any:
    """Authenticated REST request for travel requirements and safety advisories (Step 21)."""
    tenant_id = getattr(user, "tenant_id", "default")
    return await provider.search_requirements(request=request, tenant_id=tenant_id)
