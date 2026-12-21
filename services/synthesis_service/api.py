"""Itinerary & Synthesis Service REST and Health Check API."""

from typing import Any

from fastapi import FastAPI, HTTPException, status

from services.common.db import db_health_check
from services.core.config import get_settings
from services.synthesis_service.synthesizer import SynthesisEngine

app = FastAPI(title="Itinerary & Synthesis Service", version="2.0.0")
engine = SynthesisEngine()


@app.get("/health/live")
def liveness() -> Any:
    return {"status": "UP", "service": "itinerary-synthesis-service"}


@app.get("/health/ready")
async def readiness() -> Any:
    db_ok = await db_health_check(service_name="synthesis_service")
    env = get_settings().app.environment.lower()
    if not db_ok and env in ("production", "staging"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database persistence layer unavailable (fail-closed)",
        )
    return {
        "status": "READY" if db_ok else "DEGRADED",
        "database": "connected" if db_ok else "unavailable",
        "llm_model": engine.model_name,
    }
