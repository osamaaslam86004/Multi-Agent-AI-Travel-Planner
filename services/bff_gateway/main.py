from services.contracts.v2.schemas import (
    ItineraryItemCreateRequest,
    ItineraryItemPatchRequest,
    ItineraryMoveRequest,
    ItineraryReorderRequest,
    TripCancelRequest,
    TripCreateRequest,
    TripPatchRequest,
    TripPlanRequestV2,
    TripRestoreVersionRequest,
    TripRetryRequest,
)

"""
API Gateway / Backend For Frontend (BFF) Service.
Handles OpenTelemetry distributed tracing, structured JSON logging, pre-flight FinOps budgets,
rate limiting per user/tenant, secure HTTP-only cookie sessions with rotation, anti-CSRF enforcement,
Idempotency-Key verification, trip access ACLs, Prometheus /metrics endpoint, and resilient SSE streaming.
Integrates Phase 2 Enterprise Identity MFA challenges, provider linking, invitations, soft-deletion, and security events.
"""
import asyncio
import json
import logging
import math
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from services.bff_gateway.session_manager import (
    SESSION_COOKIE_NAME,
    SessionManager,
)
from services.common.db import (
    db_archive_trip,
    db_cancel_trip_planning,
    db_create_and_start_trip_plan,
    db_create_draft_trip,
    db_create_itinerary_item,
    db_create_user_feedback,
    db_delete_itinerary_item,
    db_delete_user_preferences,
    db_duplicate_trip,
    db_get_ai_cost_report,
    db_get_login_history,
    db_get_planning_status,
    db_get_trip_detail,
    db_get_trip_versions,
    db_get_user_preferences,
    db_get_version_diff,
    db_health_check,
    db_list_user_trips,
    db_move_itinerary_item,
    db_reorder_itinerary_items,
    db_restore_trip,
    db_restore_trip_version,
    db_save_user_preferences,
    db_soft_delete_trip,
    db_start_trip_planning,
    db_update_itinerary_item,
    db_update_trip_metadata,
    init_db_pool,
    relay_outbox,
    require_trip_permission,
)
from services.common.event_bus import EventBus
from services.common.telemetry import (
    configure_structured_logging,
    get_metrics_payload,
    get_tracer,
    setup_telemetry,
)
from services.core.config import get_settings
from services.core.feature_flags import get_feature_flag_manager
from services.core.lifecycle import lifespan_manager
from services.shared.exceptions import (
    NotFoundError,
    TripStateConflictError,
    register_exception_handlers,
)
from services.shared.http_client import get_httpx_client

configure_structured_logging()
logger = logging.getLogger("travelbrain.gateway")
_settings = get_settings()
AUTH_SERVICE_URL = _settings.auth.auth_service_url
REDIS_URL = _settings.redis.url
REDIS_PASSWORD = _settings.redis.password or ""
COOKIE_NAME = _settings.security.session_cookie_name or SESSION_COOKIE_NAME
session_manager = SessionManager(redis_url=REDIS_URL, password=REDIS_PASSWORD)
event_bus = EventBus(redis_url=REDIS_URL, password=REDIS_PASSWORD)


def _require_tenant_id(principal: dict[str, Any]) -> str:
    tenant_id = principal.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated principal is missing a trusted tenant_id claim.",
        )
    return tenant_id.strip()


def _require_expected_lock_version(value: int | None, request: Request) -> int:
    if value is None:
        if_match = request.headers.get("If-Match")
        if if_match:
            try:
                value = int(if_match.strip().strip('"'))
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="If-Match must contain an integer lock version",
                ) from exc
    if value is None:
        raise HTTPException(status_code=428, detail="If-Match or expected_lock_version is required")
    return value


class _LazyHTTPClient:
    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).get(url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).post(url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).put(url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).delete(url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).patch(url, **kwargs)

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return await (await get_httpx_client()).request(method, url, **kwargs)


http_client = _LazyHTTPClient()


async def periodic_outbox_relay() -> None:
    while True:
        try:
            await relay_outbox(event_bus)
        except (
            asyncio.CancelledError,
            RuntimeError,
            ValueError,
            OSError,
            ConnectionError,
            AttributeError,
        ) as exc:
            logger.debug(f"Outbox relay background loop iteration trace: {exc}")
        await asyncio.sleep(1.0)


@asynccontextmanager
async def bff_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    async with lifespan_manager(app):
        await init_db_pool(service_name="bff_gateway")
        await get_httpx_client()
        try:
            await event_bus.connect()
            logger.info("BFF Gateway connected to Redis Event Bus.")
        except (
            RuntimeError,
            ValueError,
            OSError,
            ConnectionError,
            AttributeError,
        ) as exc:
            logger.warning(f"BFF Gateway startup event bus connect fallback: {exc}")
        relay_task = asyncio.create_task(periodic_outbox_relay())
        try:
            yield
        finally:
            relay_task.cancel()
            await event_bus.close()


app = FastAPI(
    lifespan=bff_lifespan,
    title="TravelBrain API Gateway & BFF",
    version="2.0.0",
    description="Edge Gateway, Multi-Tenant Session Barrier, OpenTelemetry Tracing, and Authenticated SSE Streaming",
)
setup_telemetry(service_name="bff-gateway", app=app)
register_exception_handlers(app)
tracer = get_tracer("travelbrain.gateway")
BASE_DIR = Path(__file__).resolve().parent.parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
templates: Any = None
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR / "static")), name="static")
    templates = Jinja2Templates(directory=str(FRONTEND_DIR / "templates"))


class TripPlanRequest(BaseModel):
    message: str = Field(
        ..., max_length=2000, description="User query bounded to max 2000 characters"
    )
    destination: str | None = Field(None, max_length=200)
    departure_city: str | None = Field(None, max_length=200)
    start_date: str | None = Field(None, max_length=50)
    end_date: str | None = Field(None, max_length=50)
    dates: str | None = Field(None, max_length=100)
    idempotency_key: str | None = Field(None, max_length=128)


class LoginRequest(BaseModel):
    email: str
    password: str | None = None
    tenant_id: str = "default"


class MFAVerifyRequest(BaseModel):
    mfa_challenge_token: str
    totp_code: str | None = None
    backup_code: str | None = None


class TripShareWebRequest(BaseModel):
    grantee_id: str
    permission_level: str = "read"
    expires_at: str | None = None


class InvitationWebRequest(BaseModel):
    email: str
    org_id: str
    role: str = "member"


class InvitationAcceptWebRequest(BaseModel):
    token: str
    password: str | None = None
    display_name: str | None = None


@app.get("/", response_class=HTMLResponse)
async def index_page(request: Request) -> Any:
    if templates:
        return templates.TemplateResponse(
            request=request, name="index.html", context={"request": request}
        )
    return HTMLResponse(
        content="<h1>TravelBrain AI Planner API Gateway Active</h1>", status_code=200
    )


@app.get("/health/live")
async def liveness_probe():
    return {"status": "UP", "service": "bff-gateway"}


@app.get("/health/ready")
async def readiness_probe():
    db_ok = await db_health_check(service_name="bff_gateway")
    env = _settings.app.environment.lower()
    redis_ok = await event_bus.health_check()
    if (not db_ok or not redis_ok) and env in ("production", "staging"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Required PostgreSQL or Redis dependency unavailable (fail-closed)",
        )
    ready = db_ok and redis_ok
    return {
        "status": "READY" if ready else "DEGRADED",
        "service": "bff-gateway",
        "database": "connected" if db_ok else "unavailable",
        "event_bus": "connected" if redis_ok else "unavailable",
    }


@app.get("/metrics")
async def metrics_endpoint():
    payload, content_type = get_metrics_payload()
    return Response(content=payload, media_type=content_type)


@app.get("/api/v1/auth/me")
async def get_current_session_user(request: Request) -> Any:
    try:
        session = await session_manager.validate_request(request, check_csrf=False)
        return {
            "authenticated": True,
            "user_id": session.get("user_id"),
            "email": session.get("email"),
            "tenant_id": _require_tenant_id(session),
            "roles": session.get("roles", "traveler").split(","),
            "csrf_token": session.get("csrf_token"),
        }
    except HTTPException:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"authenticated": False, "detail": "Unauthenticated"},
        )


# Direct Login Route with MFA challenge support
@app.post("/api/v1/auth/login")
async def bff_login(req: LoginRequest, request: Request, response: Response) -> Any:
    client_ip = request.client.host if request.client else "127.0.0.1"
    rate_ok = await session_manager.check_rate_limit(
        client_identifier=f"login:{client_ip}",
        tenant_id="public-auth",
        max_requests=10,
        window_seconds=60,
    )
    if not rate_ok:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication requests.",
        )
    client = httpx.AsyncClient()
    async with client:
        try:
            auth_resp = await client.post(
                f"{AUTH_SERVICE_URL}/api/v1/auth/login",
                headers={
                    "X-Forwarded-For": client_ip,
                    "X-Client-User-Agent": request.headers.get("User-Agent", ""),
                },
                json=req.model_dump(),
                timeout=5.0,
            )
        except httpx.HTTPError as exc:
            logger.error(f"Failed contacting Auth service: {exc}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service unreachable.",
            )
    if auth_resp.status_code != 200:
        raise HTTPException(
            status_code=auth_resp.status_code, detail=auth_resp.json().get("detail")
        )
    token_data = auth_resp.json()
    if token_data.get("mfa_required"):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "mfa_required": True,
                "mfa_challenge_token": token_data.get("mfa_challenge_token"),
                "mfa_methods": token_data.get("mfa_methods", ["totp", "backup_code"]),
                "user_id": token_data.get("user_id"),
            },
        )
    jwt_token = token_data["access_token"]
    user_id = token_data["user_id"]
    email = token_data["email"]
    roles = token_data.get("roles", ["traveler"])
    resolved_tenant = token_data.get("tenant_id", req.tenant_id)
    old_sid = request.cookies.get(COOKIE_NAME)
    session_id, csrf_token = await session_manager.create_session(
        jwt_token=jwt_token,
        refresh_token=token_data.get("refresh_token"),
        user_id=user_id,
        email=email,
        tenant_id=resolved_tenant,
        roles=roles,
        old_session_id=old_sid,
    )
    is_secure = request.url.scheme == "https" or _settings.security.cookie_secure
    response.set_cookie(
        key=COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=is_secure,
        samesite=cast(Any, _settings.security.cookie_samesite or "lax"),
        max_age=86400,
    )
    return {
        "authenticated": True,
        "user_id": user_id,
        "email": email,
        "roles": roles,
        "tenant_id": resolved_tenant,
        "csrf_token": csrf_token,
        "expires_in": 86400,
    }


# MFA Verification Route
@app.post("/api/v1/auth/mfa/verify")
async def bff_mfa_verify(req: MFAVerifyRequest, request: Request, response: Response) -> Any:
    client = httpx.AsyncClient()
    async with client:
        try:
            auth_resp = await client.post(
                f"{AUTH_SERVICE_URL}/api/v1/auth/mfa/verify-login",
                headers={
                    "X-Forwarded-For": request.client.host if request.client else "127.0.0.1",
                    "X-Client-User-Agent": request.headers.get("User-Agent", ""),
                },
                json=req.model_dump(),
                timeout=5.0,
            )
        except httpx.HTTPError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service unreachable.",
            )
    if auth_resp.status_code != 200:
        raise HTTPException(
            status_code=auth_resp.status_code,
            detail=auth_resp.json().get("detail", "MFA verification failed"),
        )
    token_data = auth_resp.json()
    jwt_token = token_data["access_token"]
    user_id = token_data["user_id"]
    email = token_data["email"]
    roles = token_data.get("roles", ["traveler"])
    resolved_tenant = _require_tenant_id(token_data)
    old_sid = request.cookies.get(COOKIE_NAME)
    session_id, csrf_token = await session_manager.create_session(
        jwt_token=jwt_token,
        refresh_token=token_data.get("refresh_token"),
        user_id=user_id,
        email=email,
        tenant_id=resolved_tenant,
        roles=roles,
        old_session_id=old_sid,
    )
    is_secure = request.url.scheme == "https" or _settings.security.cookie_secure
    response.set_cookie(
        key=COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=is_secure,
        samesite=cast(Any, _settings.security.cookie_samesite or "lax"),
        max_age=86400,
    )
    return {
        "authenticated": True,
        "user_id": user_id,
        "email": email,
        "roles": roles,
        "tenant_id": resolved_tenant,
        "csrf_token": csrf_token,
        "expires_in": 86400,
    }


# OIDC authorization transaction
@app.get("/api/v1/auth/{provider}/login")
async def oidc_login_initiate(
    provider: str,
    request: Request,
    redirect_uri: str | None = None,
    org_id: str | None = None,
) -> Any:
    if provider not in {"google", "entra", "github", "generic_oidc"}:
        raise HTTPException(status_code=400, detail="Unsupported provider")
    callback_uri = redirect_uri or str(request.url_for("oidc_callback", provider=provider))
    parsed_callback = __import__("urllib.parse", fromlist=["urlparse"]).urlparse(callback_uri)
    parsed_origin = __import__("urllib.parse", fromlist=["urlparse"]).urlparse(
        str(request.base_url)
    )
    if (
        parsed_callback.scheme not in ("https", "http")
        or parsed_callback.netloc != parsed_origin.netloc
    ):
        raise HTTPException(status_code=400, detail="Redirect URI must be same-origin")
    client = httpx.AsyncClient()
    async with client:
        try:
            auth_response = await client.get(
                f"{AUTH_SERVICE_URL}/api/v1/auth/oidc/authorize-url",
                params={
                    "provider": provider,
                    "redirect_uri": callback_uri,
                    "org_id": org_id or "",
                },
                timeout=8.0,
            )
            auth_response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail="Auth service authorization initiation unavailable",
            ) from exc
    return RedirectResponse(url=auth_response.json()["authorization_url"])


@app.get("/api/v1/auth/{provider}/callback")
async def oidc_callback(provider: str, code: str, state: str, request: Request) -> Any:
    redirect_uri = str(request.url_for("oidc_callback", provider=provider))
    exchange_payload = {
        "provider": provider,
        "code": code,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    client = httpx.AsyncClient()
    async with client:
        try:
            resp = await client.post(
                f"{AUTH_SERVICE_URL}/api/v1/auth/oidc/login",
                headers={
                    "X-Forwarded-For": request.client.host if request.client else "127.0.0.1",
                    "X-Client-User-Agent": request.headers.get("User-Agent", ""),
                },
                json=exchange_payload,
                timeout=8.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=503, detail="Auth service unavailable") from exc
    if resp.status_code != 200:
        raise HTTPException(
            status_code=resp.status_code,
            detail=resp.json().get("detail", "OIDC login failed"),
        )
    token_data = resp.json()
    if token_data.get("mfa_required"):
        return RedirectResponse(
            url=f"/#mfa?token={token_data.get('mfa_challenge_token')}", status_code=302
        )
    old_sid = request.cookies.get(COOKIE_NAME)
    session_id, _csrf_token = await session_manager.create_session(
        jwt_token=token_data["access_token"],
        refresh_token=token_data.get("refresh_token"),
        user_id=token_data["user_id"],
        email=token_data["email"],
        tenant_id=_require_tenant_id(token_data),
        roles=token_data.get("roles", ["traveler"]),
        old_session_id=old_sid,
    )
    redirect_resp = RedirectResponse(url="/", status_code=302)
    is_secure = request.url.scheme == "https" or _settings.security.cookie_secure
    redirect_resp.set_cookie(
        key=COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        max_age=86400,
    )
    return redirect_resp


@app.post("/api/v1/auth/logout")
async def bff_logout(request: Request, response: Response) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    sid = request.cookies.get(COOKIE_NAME)
    if sid:
        try:
            client = httpx.AsyncClient()
            async with client:
                await client.post(
                    f"{AUTH_SERVICE_URL}/api/v1/users/me/sessions/revoke",
                    json={"session_id": sid},
                    headers={"Authorization": f"Bearer {session.get('jwt')}"},
                    timeout=3.0,
                )
        except (
            httpx.HTTPError,
            RuntimeError,
            ValueError,
            OSError,
            ConnectionError,
            AttributeError,
        ) as exc:
            logger.warning(f"Upstream auth service session revoke warning: {exc}")
        await session_manager.destroy_session(sid, tenant_id=_require_tenant_id(session))
    response.delete_cookie(COOKIE_NAME)
    return {"status": "logged_out"}


# Provider Linking Proxies
@app.post("/api/v1/users/me/providers/link")
async def proxy_link_provider(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    client = httpx.AsyncClient()
    async with client:
        resp = await client.post(
            f"{AUTH_SERVICE_URL}/api/v1/users/me/providers/link",
            json=body,
            headers={"Authorization": f"Bearer {session.get('jwt')}"},
            timeout=5.0,
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.json().get("detail"))
    return resp.json()


@app.delete("/api/v1/users/me/providers/unlink/{provider}")
async def proxy_unlink_provider(provider: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    client = httpx.AsyncClient()
    async with client:
        resp = await client.delete(
            f"{AUTH_SERVICE_URL}/api/v1/users/me/providers/{provider}",
            headers={"Authorization": f"Bearer {session.get('jwt')}"},
            timeout=5.0,
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.json().get("detail"))
    return resp.json()


# Account Soft-Deletion Proxies
@app.post("/api/v1/users/me/delete-account")
async def proxy_delete_account(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    client = httpx.AsyncClient()
    async with client:
        resp = await client.delete(
            f"{AUTH_SERVICE_URL}/api/v1/users/me",
            headers={"Authorization": f"Bearer {session.get('jwt')}"},
            timeout=5.0,
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.json().get("detail"))
    return resp.json()


@app.post("/api/v1/users/me/cancel-deletion")
async def proxy_cancel_deletion(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    client = httpx.AsyncClient()
    async with client:
        resp = await client.post(
            f"{AUTH_SERVICE_URL}/api/v1/users/me/cancel-deletion",
            headers={"Authorization": f"Bearer {session.get('jwt')}"},
            timeout=5.0,
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.json().get("detail"))
    return resp.json()


# Security Events & Device Management Proxies
@app.get("/api/v1/users/me/security-events")
async def proxy_security_events(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    history = await db_get_login_history(str(session.get("user_id") or ""), limit=50)
    return {"security_events": history}


@app.get("/api/v1/users/me/sessions")
async def proxy_list_sessions(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    sessions = await session_manager.list_user_sessions(
        str(session.get("user_id") or ""), _require_tenant_id(session)
    )
    return {
        "sessions": sessions,
        "current_session_id": request.cookies.get(COOKIE_NAME),
    }


@app.delete("/api/v1/users/me/sessions/{sid}")
async def proxy_revoke_session(sid: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    target = await session_manager.get_session(sid, tenant_id=_require_tenant_id(session))
    if not target or target.get("user_id") != session.get("user_id"):
        raise HTTPException(status_code=404, detail="Session not found")
    client = httpx.AsyncClient()
    async with client:
        try:
            upstream = await client.post(
                f"{AUTH_SERVICE_URL}/api/v1/users/me/sessions/revoke",
                json={"session_id": sid},
                headers={"Authorization": f"Bearer {session.get('jwt')}"},
                timeout=5.0,
            )
            upstream.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail="Upstream token revocation unavailable"
            ) from exc
    await session_manager.revoke_session(sid, tenant_id=_require_tenant_id(session))
    return {"status": "revoked", "session_id": sid}


@app.post("/api/v1/users/me/logout-all")
async def proxy_logout_all(request: Request, response: Response) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    client = httpx.AsyncClient()
    async with client:
        try:
            upstream = await client.post(
                f"{AUTH_SERVICE_URL}/api/v1/users/me/logout-all",
                headers={"Authorization": f"Bearer {session.get('jwt')}"},
                timeout=5.0,
            )
            upstream.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail="Upstream logout-all unavailable; local sessions preserved",
            ) from exc
    await session_manager.logout_user_all_devices(
        str(session.get("user_id") or ""), tenant_id=_require_tenant_id(session)
    )
    response.delete_cookie(key=COOKIE_NAME)
    return {"status": "logged_out_all"}


# ==============================================================================
# Phase 4 Trip Lifecycle & Itinerary Management REST API Routes
# ==============================================================================
@app.post("/api/v1/trips", status_code=201)
async def create_trip_draft(req: TripCreateRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id = session["user_id"]
    tenant_id = _require_tenant_id(session)
    draft = await db_create_draft_trip(
        tenant_id=tenant_id,
        user_id=user_id,
        title=req.title,
        user_query=req.user_query,
        destination=req.destination or "",
        departure_city=req.departure_city,
        start_date=req.start_date,
        end_date=req.end_date,
        currency=req.currency,
        metadata=req.metadata,
    )
    return draft


@app.get("/api/v1/trips")
async def list_trips(
    request: Request,
    limit: int = 20,
    cursor: str | None = None,
    status: str | None = None,
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    res = await db_list_user_trips(
        user_id,
        tenant_id=tenant_id,
        limit=limit,
        cursor=cursor,
        status=status,
        replica=True,
    )
    return res


@app.get("/api/v1/trips/{trip_id}")
async def get_trip_detail(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="read"
    )
    try:
        detail = await db_get_trip_detail(
            trip_id=trip["trip_id"], tenant_id=tenant_id, replica=False
        )
        return detail
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.delete("/api/v1/trips/{trip_id}")
async def delete_trip(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="delete"
    )
    deleted = await db_soft_delete_trip(
        tenant_id=tenant_id, trip_id=trip["trip_id"], user_id=user_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Trip '{trip_id}' not found")
    return {"status": "deleted", "trip_id": trip_id}


@app.get("/api/v1/trips/{trip_id}/planning-status")
async def get_planning_status(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="read"
    )
    status_data = await db_get_planning_status(tenant_id=tenant_id, trip_id=trip["trip_id"])
    return status_data


@app.get("/api/v1/trips/{trip_id}/versions/{version_number}/diff")
async def get_version_diff(
    trip_id: str, version_number: int, request: Request, against: str = "current"
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="read"
    )
    res = await db_get_version_diff(
        tenant_id=tenant_id,
        trip_id=trip["trip_id"],
        version_number=version_number,
        against=against,
        replica=True,
    )
    return res


@app.post("/api/v1/trips/{trip_id}/versions/{version_number}/restore")
async def restore_trip_version(
    trip_id: str, version_number: int, req: TripRestoreVersionRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    expected_lock = _require_expected_lock_version(req.expected_lock_version, request)
    try:
        res = await db_restore_trip_version(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            version_number=version_number,
            expected_lock_version=expected_lock,
            change_summary=req.change_summary,
        )
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/v1/trips/{trip_id}/versions")
async def list_trip_versions(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="read"
    )
    versions = await db_get_trip_versions(tenant_id=tenant_id, trip_id=trip["trip_id"])
    return {"trip_id": trip_id, "versions": versions}


async def acquire_workflow_lock(
    tenant_id: str, trip_id: str, correlation_id: str, lease_seconds: int = 300
) -> bool:
    """Acquires tenant-scoped Redis fast-path workflow lock (Section 6.4)."""
    if not event_bus.client:
        return True
    lock_key = f"tenant:{tenant_id}:trip:{trip_id}:workflow-lock"
    try:
        acquired = await event_bus.client.set(lock_key, correlation_id, nx=True, ex=lease_seconds)
        return bool(acquired)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        logger.warning(
            f"Failed to acquire Redis lock '{lock_key}': {exc}. Falling back to DB authority."
        )
        return True


async def release_workflow_lock(tenant_id: str, trip_id: str, correlation_id: str) -> None:
    """Releases tenant-scoped Redis fast-path workflow lock via Lua script (Section 6.4)."""
    if not event_bus.client:
        return
    lock_key = f"tenant:{tenant_id}:trip:{trip_id}:workflow-lock"
    lua_script = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then
        return redis.call('DEL', KEYS[1])
    else
        return 0
    end
    """
    try:
        await event_bus.client.eval(lua_script, 1, lock_key, correlation_id)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        logger.warning(f"Failed to release Redis lock '{lock_key}': {exc}")


@app.post("/api/v1/trips/{trip_id}/plan", status_code=202)
async def plan_existing_trip(trip_id: str, plan_req: TripPlanRequestV2, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="plan"
    )
    idempotency_key = (
        plan_req.idempotency_key
        or request.headers.get("X-Idempotency-Key")
        or request.headers.get("Idempotency-Key")
        or f"idem_{uuid.uuid4().hex[:16]}"
    )
    temp_cid = f"cid_{uuid.uuid4().hex[:12]}"
    if not await acquire_workflow_lock(tenant_id, trip_id, temp_cid):
        raise HTTPException(
            status_code=409,
            detail=f"A planning workflow is already in progress for trip '{trip_id}'.",
        )
    query = plan_req.user_query or plan_req.query or ""
    try:
        res = await db_start_trip_planning(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            mode=plan_req.mode,
            idempotency_key=idempotency_key,
            user_query=query,
            target_day=plan_req.target_day,
            target_section=plan_req.target_section,
            preserve_user_edits=plan_req.preserve_user_edits,
            cache_control_no_cache=(
                "no-cache" in request.headers.get("Cache-Control", "").casefold()
            ),
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/cancel")
async def cancel_trip_workflow(
    trip_id: str, cancel_req: TripCancelRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="cancel"
    )
    res = await db_cancel_trip_planning(
        tenant_id=tenant_id,
        trip_id=trip["trip_id"],
        user_id=user_id,
        reason=cancel_req.reason,
    )
    target_cid = res.get("correlation_id") or trip_id
    try:
        if not event_bus.client:
            await event_bus.connect()
        from services.synthesis_service.barrier import BarrierStateMachine

        barrier_sm = BarrierStateMachine(event_bus.client)
        await barrier_sm.cancel_barrier(target_cid, tenant_id=tenant_id)
    except (
        RuntimeError,
        ValueError,
        OSError,
        ConnectionError,
        AttributeError,
        TimeoutError,
    ) as exc:
        logger.warning(f"Failed to cancel Redis barrier for '{target_cid}': {exc}")
    try:
        await event_bus.publish_progress(
            target_cid,
            {
                "stage": "cancelled",
                "message": f"Planning cancelled: {cancel_req.reason or 'User requested cancellation'}",
                "status": "CANCELLED",
            },
            tenant_id=tenant_id,
        )
    except (
        RuntimeError,
        ValueError,
        OSError,
        ConnectionError,
        AttributeError,
        TimeoutError,
    ) as exc:
        logger.warning(f"Failed to publish cancellation progress for '{target_cid}': {exc}")
    return res


@app.post("/api/v1/trips/{trip_id}/retry", status_code=202)
async def retry_trip_domains(trip_id: str, retry_req: TripRetryRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="plan"
    )
    idempotency_key = (
        retry_req.idempotency_key
        or request.headers.get("X-Idempotency-Key")
        or request.headers.get("Idempotency-Key")
        or f"retry_{uuid.uuid4().hex[:12]}"
    )
    res = await db_start_trip_planning(
        tenant_id=tenant_id,
        trip_id=trip["trip_id"],
        user_id=user_id,
        mode="full",
        idempotency_key=idempotency_key,
        user_query="Retry failed domains",
        cache_control_no_cache="no-cache" in request.headers.get("Cache-Control", "").casefold(),
    )
    return res


@app.post("/api/v1/trips/{trip_id}/archive")
async def archive_trip(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="archive"
    )
    try:
        res = await db_archive_trip(tenant_id=tenant_id, trip_id=trip["trip_id"], user_id=user_id)
        return res
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/restore")
async def restore_archived_trip(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="restore"
    )
    try:
        res = await db_restore_trip(tenant_id=tenant_id, trip_id=trip["trip_id"], user_id=user_id)
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/duplicate", status_code=201)
async def duplicate_trip(trip_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="read"
    )
    try:
        res = await db_duplicate_trip(tenant_id=tenant_id, trip_id=trip["trip_id"], user_id=user_id)
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/itinerary-items/reorder")
async def reorder_itinerary_items(
    trip_id: str, req: ItineraryReorderRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    try:
        res = await db_reorder_itinerary_items(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            day_number=req.day_number,
            ordered_item_ids=req.ordered_item_ids,
            expected_lock_version=_require_expected_lock_version(
                req.expected_lock_version, request
            ),
        )
        return {"items": res}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/itinerary-items/{item_id}/move")
async def move_itinerary_item(
    trip_id: str, item_id: str, req: ItineraryMoveRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    try:
        res = await db_move_itinerary_item(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            item_id=item_id,
            target_day_number=req.target_day_number,
            target_sort_order=req.target_sort_order,
            expected_lock_version=_require_expected_lock_version(
                req.expected_lock_version, request
            ),
        )
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/itinerary-items", status_code=201)
async def add_itinerary_item(
    trip_id: str, req: ItineraryItemCreateRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    item_dict = req.model_dump()
    item_dict["trip_id"] = trip.get("trip_id")
    item_dict["tenant_id"] = tenant_id
    item_dict["user_id"] = user_id
    item_dict["expected_lock_version"] = _require_expected_lock_version(
        req.expected_lock_version, request
    )
    try:
        item_id = await db_create_itinerary_item(item_dict)
        return {"item_id": item_id, "status": "created"}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.patch("/api/v1/trips/{trip_id}/itinerary-items/{item_id}")
async def patch_itinerary_item(
    trip_id: str, item_id: str, req: ItineraryItemPatchRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    patch_dict = {k: v for k, v in req.model_dump().items() if v is not None}
    try:
        res = await db_update_itinerary_item(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            item_id=item_id,
            patch_dict=patch_dict,
            expected_lock_version=_require_expected_lock_version(
                req.expected_lock_version, request
            ),
        )
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.delete("/api/v1/trips/{trip_id}/itinerary-items/{item_id}")
async def delete_itinerary_item(trip_id: str, item_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    expected_lock = _require_expected_lock_version(None, request)
    try:
        deleted = await db_delete_itinerary_item(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            item_id=item_id,
            expected_lock_version=expected_lock,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Item '{item_id}' not found")
        return {"status": "deleted", "item_id": item_id}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/v1/trips/{trip_id}/itinerary/regenerate", status_code=202)
async def regenerate_itinerary(trip_id: str, req: TripPlanRequestV2, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="plan"
    )
    idempotency_key = (
        req.idempotency_key
        or request.headers.get("X-Idempotency-Key")
        or request.headers.get("Idempotency-Key")
        or f"regen_{uuid.uuid4().hex[:12]}"
    )
    res = await db_start_trip_planning(
        tenant_id=tenant_id,
        trip_id=trip["trip_id"],
        user_id=user_id,
        mode=req.mode,
        idempotency_key=idempotency_key,
        user_query=req.user_query or "Targeted regeneration",
        target_day=req.target_day,
        target_section=req.target_section,
        preserve_user_edits=req.preserve_user_edits,
        cache_control_no_cache="no-cache" in request.headers.get("Cache-Control", "").casefold(),
    )
    return res


@app.post("/api/v1/trips/plan")
@app.post("/api/v1/plan")
async def initiate_trip_plan(
    plan_req: TripPlanRequest, request: Request, response: Response
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id = session["user_id"]
    tenant_id = _require_tenant_id(session)
    idempotency_key = (
        plan_req.idempotency_key
        or request.headers.get("X-Idempotency-Key")
        or request.headers.get("Idempotency-Key")
        or f"plan_{uuid.uuid4().hex[:16]}"
    )
    with tracer.start_as_current_span("ai.plan.request") as request_span:
        request_span.set_attribute("ai.tenant_id", tenant_id)
        request_span.set_attribute("ai.user_id", str(user_id))
        plan_res = await db_create_and_start_trip_plan(
            tenant_id=tenant_id,
            user_id=user_id,
            title=plan_req.destination or "New Trip Plan",
            user_query=plan_req.message,
            destination=plan_req.destination,
            departure_city=plan_req.departure_city,
            start_date=plan_req.start_date,
            end_date=plan_req.end_date,
            mode="full",
            idempotency_key=idempotency_key,
            cache_control_no_cache=(
                "no-cache" in request.headers.get("Cache-Control", "").casefold()
            ),
        )
        request_span.set_attribute("ai.trip_id", str(plan_res.get("trip_id", "")))
        request_span.set_attribute("ai.correlation_id", str(plan_res.get("correlation_id", "")))
        request_span.set_attribute("ai.attempt_id", str(plan_res.get("attempt_id", "")))
        return plan_res


@app.get("/api/v1/trips/{correlation_id}/stream")
@app.get("/api/v1/events/stream/{correlation_id}")
async def stream_planning_events(correlation_id: str, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    await require_trip_permission(
        user_id=user_id, trip_id=correlation_id, tenant_id=tenant_id, action="read"
    )

    async def event_generator() -> AsyncGenerator[str, None]:
        channel_name = f"travel:tenant_{tenant_id}:events"
        pubsub_compat = f"tenant:{tenant_id}:events:{correlation_id}"
        pubsub_canon = f"trip:stream:{tenant_id}:{correlation_id}"
        pubsub = None
        if event_bus.client:
            pubsub = event_bus.client.pubsub()
            await pubsub.subscribe(channel_name, pubsub_compat, pubsub_canon)
        yield (
            "data: " + json.dumps({"stage": "connected", "correlation_id": correlation_id}) + "\n\n"
        )
        try:
            while True:
                if await request.is_disconnected():
                    break
                if pubsub:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if msg and msg.get("type") == "message":
                        data_str = msg.get("data")
                        if data_str:
                            try:
                                parsed = json.loads(data_str)
                                msg_cid = parsed.get("correlation_id") or parsed.get(
                                    "data", {}
                                ).get("correlation_id")
                                if msg_cid in (
                                    correlation_id,
                                    f"trip_{correlation_id}",
                                ):
                                    yield f"data: {json.dumps(parsed)}\n\n"
                                    if parsed.get("status") in (
                                        "COMPLETED",
                                        "PARTIAL",
                                        "FAILED",
                                        "CANCELLED",
                                    ):
                                        break
                            except json.JSONDecodeError:
                                yield f"data: {data_str}\n\n"
                await asyncio.sleep(0.5)
        finally:
            if pubsub:
                await pubsub.unsubscribe(channel_name)
                await pubsub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/v1/trips/{correlation_id}/share")
async def share_trip(correlation_id: str, req: TripShareWebRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    await require_trip_permission(
        user_id=user_id, trip_id=correlation_id, tenant_id=tenant_id, action="share"
    )
    async with httpx.AsyncClient() as c:
        resp = await c.post(
            f"{AUTH_SERVICE_URL}/api/v1/trips/share",
            json={
                "trip_id": correlation_id,
                "grantee_id": req.grantee_id,
                "permission_level": req.permission_level,
                "expires_at": req.expires_at,
            },
            headers={"Authorization": f"Bearer {session.get('jwt')}"},
            timeout=5.0,
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.json().get("detail"))
    return resp.json()


@app.patch("/api/v1/trips/{trip_id}")
async def patch_trip_metadata(trip_id: str, patch_req: TripPatchRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    trip = await require_trip_permission(
        user_id=user_id, trip_id=trip_id, tenant_id=tenant_id, action="edit"
    )
    expected_lock = _require_expected_lock_version(patch_req.expected_lock_version, request)
    try:
        res = await db_update_trip_metadata(
            tenant_id=tenant_id,
            trip_id=trip["trip_id"],
            user_id=user_id,
            patch_dict=patch_req.model_dump(),
            expected_lock_version=expected_lock,
        )
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TripStateConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.put("/api/v1/auth/profile")
async def bff_update_profile(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    if "x-sudo-token" in request.headers:
        headers["X-Sudo-Token"] = request.headers["x-sudo-token"]
    resp = await http_client.put(f"{AUTH_SERVICE_URL}/api/v1/users/me", json=body, headers=headers)
    if resp.status_code != 200:
        raise HTTPException(
            status_code=resp.status_code,
            detail=resp.json().get("detail", "Profile update failed"),
        )
    return resp.json()


@app.post("/api/v1/auth/magic-link")
async def bff_magic_link_request(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/auth/magic-link", json=body)
    return (
        resp.json()
        if resp.status_code == 200
        else Response(content=resp.content, status_code=resp.status_code)
    )


@app.post("/api/v1/auth/magic-link/verify")
async def bff_magic_link_verify(request: Request, response: Response) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/auth/magic-link/verify", json=body)
    if resp.status_code == 200:
        data = resp.json()
        sid, csrf = await session_manager.create_session(
            jwt_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            user_id=data["user_id"],
            email=data["email"],
            tenant_id=_require_tenant_id(data),
            roles=data.get("roles", []),
        )
        response.set_cookie(key=SESSION_COOKIE_NAME, value=sid, httponly=True, samesite="lax")
        return {"authenticated": True, "csrf_token": csrf, "user_id": data["user_id"]}
    raise HTTPException(
        status_code=resp.status_code,
        detail=resp.json().get("detail", "Magic link verification failed"),
    )


@app.post("/api/v1/auth/password-reset/request")
async def bff_password_reset_request(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/users/recovery", json=body)
    return Response(content=resp.content, status_code=resp.status_code)


@app.post("/api/v1/auth/password-reset/confirm")
async def bff_password_reset_confirm(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/users/recovery/confirm", json=body)
    return Response(content=resp.content, status_code=resp.status_code)


@app.post("/api/v1/auth/verify-email/request")
async def bff_verify_email_request(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/users/verify-email/request", headers=headers
    )
    return Response(content=resp.content, status_code=resp.status_code)


@app.post("/api/v1/auth/verify-email/confirm")
async def bff_verify_email_confirm(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/users/verify-email/confirm", json=body
    )
    return Response(content=resp.content, status_code=resp.status_code)


@app.post("/api/v1/auth/invitations")
async def bff_create_invitation(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    org_id = body.get("org_id", "default")
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    if "x-sudo-token" in request.headers:
        headers["X-Sudo-Token"] = request.headers["x-sudo-token"]
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/orgs/{org_id}/invitations",
        json=body,
        headers=headers,
    )
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/invitations/accept")
async def bff_accept_invitation(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/invitations/accept", json=body)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/mfa/enroll")
async def bff_mfa_enroll(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/users/me/mfa/enroll", headers=headers)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/mfa/verify-enrollment")
async def bff_mfa_verify_enrollment(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/users/me/mfa/verify", json=body, headers=headers
    )
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/mfa/disable")
async def bff_mfa_disable(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    if "x-sudo-token" in request.headers:
        headers["X-Sudo-Token"] = request.headers["x-sudo-token"]
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/users/me/mfa/disable", json=body, headers=headers
    )
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/reauthenticate")
async def bff_reauthenticate(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/auth/reauthenticate", json=body, headers=headers
    )
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/refresh")
async def bff_refresh_tokens(request: Request, response: Response) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    refresh_token = session.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No refresh token in session")
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/auth/refresh", json={"refresh_token": refresh_token}
    )
    if resp.status_code == 200:
        data = resp.json()
        new_sid, new_csrf = await session_manager.create_session(
            jwt_token=data["access_token"],
            refresh_token=data.get("refresh_token", refresh_token),
            user_id=data["user_id"],
            email=data["email"],
            tenant_id=_require_tenant_id(data),
            roles=data.get("roles", []),
            old_session_id=session["session_id"],
        )
        response.set_cookie(key=SESSION_COOKIE_NAME, value=new_sid, httponly=True, samesite="lax")
        return {"status": "refreshed", "csrf_token": new_csrf}
    raise HTTPException(status_code=resp.status_code, detail="Token refresh failed")


@app.get("/api/v1/auth/organizations")
async def bff_list_orgs(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.get(f"{AUTH_SERVICE_URL}/api/v1/users/me/orgs", headers=headers)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/organizations/switch")
async def bff_switch_org(request: Request, response: Response) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    body = await request.json()
    headers = {"Authorization": f"Bearer {session['jwt']}"}
    resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/users/me/switch-org", json=body, headers=headers
    )
    if resp.status_code == 200:
        data = resp.json()
        new_sid, new_csrf = await session_manager.create_session(
            jwt_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            user_id=data["user_id"],
            email=data["email"],
            tenant_id=_require_tenant_id(data),
            roles=data.get("roles", []),
            old_session_id=session["session_id"],
        )
        response.set_cookie(key=SESSION_COOKIE_NAME, value=new_sid, httponly=True, samesite="lax")
        return {
            "status": "switched",
            "csrf_token": new_csrf,
            "roles": data.get("roles", []),
        }
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/sso/discover")
async def bff_sso_discover(request: Request) -> Any:
    body = await request.json()
    resp = await http_client.post(f"{AUTH_SERVICE_URL}/api/v1/auth/sso/discover", json=body)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
    )


@app.post("/api/v1/auth/saml/acs")
async def bff_saml_acs(request: Request) -> Any:
    form_data = await request.form()
    saml_resp = form_data.get("SAMLResponse")
    relay_state = str(form_data.get("RelayState") or "/")
    upstream_resp = await http_client.post(
        f"{AUTH_SERVICE_URL}/api/v1/auth/saml/acs",
        headers={
            "X-Forwarded-For": request.client.host if request.client else "127.0.0.1",
            "X-Client-User-Agent": request.headers.get("User-Agent", ""),
        },
        data={"SAMLResponse": saml_resp, "RelayState": relay_state},
    )
    if upstream_resp.status_code == 200:
        data = upstream_resp.json()
        sid, _csrf = await session_manager.create_session(
            jwt_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            user_id=data["user_id"],
            email=data["email"],
            tenant_id=_require_tenant_id(data),
            roles=data.get("roles", []),
        )
        target_url = (
            relay_state
            if relay_state and relay_state.startswith("/") and not relay_state.startswith("//")
            else "/"
        )
        redirect_resp = RedirectResponse(url=target_url, status_code=302)
        is_secure = request.url.scheme == "https" or _settings.security.cookie_secure
        redirect_resp.set_cookie(
            key=COOKIE_NAME,
            value=sid,
            httponly=True,
            secure=is_secure,
            samesite=cast(Any, _settings.security.cookie_samesite or "lax"),
            max_age=86400,
        )
        return redirect_resp
    return Response(
        content=upstream_resp.content,
        status_code=upstream_resp.status_code,
        media_type="application/json",
    )


class PreferenceUpdateRequest(BaseModel):
    preferred_currency: str = "USD"
    preferred_pace: str = "moderate"
    budget_tier: str = "mid_range"
    dietary_restrictions: list[str] = Field(default_factory=list)
    preferred_airlines: list[str] = Field(default_factory=list)
    preferred_hotel_chains: list[str] = Field(default_factory=list)
    accessibility_needs: list[str] = Field(default_factory=list)
    personalization_enabled: bool = False
    inferred_preferences_enabled: bool = False
    preference_sources: dict[str, str] = Field(default_factory=dict)
    additional_preferences: dict[str, Any] = Field(default_factory=dict)
    preference_weights: dict[str, float] = Field(default_factory=dict)
    preference_expirations: dict[str, str] = Field(default_factory=dict)
    preference_scope: str = "user"
    preference_confirmed: bool = True


@app.get("/api/v1/me/preferences")
async def review_my_preferences(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    return await db_get_user_preferences(session["user_id"], tenant_id=_require_tenant_id(session))


@app.put("/api/v1/me/preferences")
async def edit_my_preferences(payload: PreferenceUpdateRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    tenant_id, user_id = _require_tenant_id(session), session["user_id"]
    values = payload.model_dump()
    allowed_preference_keys = {
        "accommodation_type",
        "hotel_star_range",
        "activity_interests",
        "avoided_activities",
        "preferred_transportation",
        "travel_style",
        "preferred_trip_duration_days",
        "climate_preferences",
        "group_context",
    }
    if values["additional_preferences"].keys() - allowed_preference_keys:
        raise HTTPException(status_code=422, detail="Unsupported preference category")
    preference_keys = {
        "preferred_currency",
        "preferred_pace",
        "budget_tier",
        "dietary_restrictions",
        "preferred_airlines",
        "preferred_hotel_chains",
        "accessibility_needs",
        *allowed_preference_keys,
    }
    if values["preference_scope"] != "user":
        raise HTTPException(status_code=422, detail="Saved preference scope must be 'user'")
    if values["preference_sources"].keys() - preference_keys:
        raise HTTPException(status_code=422, detail="Unsupported preference source key")
    if any(
        source not in {"explicit", "user_confirmed", "inferred"}
        for source in values["preference_sources"].values()
    ):
        raise HTTPException(status_code=422, detail="Invalid preference source")
    sensitive_preference_keys = {"dietary_restrictions", "accessibility_needs"}
    if any(
        key in sensitive_preference_keys and source == "inferred"
        for key, source in values["preference_sources"].items()
    ):
        raise HTTPException(
            status_code=422,
            detail="Sensitive dietary and accessibility preferences cannot be inferred",
        )
    if values["preference_weights"].keys() - preference_keys:
        raise HTTPException(status_code=422, detail="Unsupported preference weight key")
    if any(
        not math.isfinite(weight) or not 0 < weight <= 1
        for weight in values["preference_weights"].values()
    ):
        raise HTTPException(status_code=422, detail="Preference weights must be in (0, 1]")
    if values["preference_expirations"].keys() - preference_keys:
        raise HTTPException(status_code=422, detail="Unsupported preference expiration key")
    try:
        for expiration in values["preference_expirations"].values():
            datetime.fromisoformat(expiration)
    except (AttributeError, ValueError):
        raise HTTPException(status_code=422, detail="Preference expirations must be ISO-8601")
    if values["preferred_pace"] not in {"relaxed", "moderate", "fast"}:
        raise HTTPException(status_code=422, detail="Invalid preferred_pace")
    if values["budget_tier"] not in {"budget", "mid_range", "luxury"}:
        raise HTTPException(status_code=422, detail="Invalid budget_tier")
    values.update(user_id=user_id, tenant_id=tenant_id)
    await db_save_user_preferences(values)
    return await db_get_user_preferences(user_id, tenant_id=tenant_id)


@app.delete("/api/v1/me/preferences", status_code=204, response_class=Response, response_model=None)
async def delete_my_preferences(request: Request) -> Response:
    session = await session_manager.validate_request(request, check_csrf=True)
    await db_delete_user_preferences(session["user_id"], tenant_id=_require_tenant_id(session))
    return Response(status_code=204)


@app.post("/api/v1/me/preferences/clear")
async def clear_my_preferences(request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    tenant_id, user_id = _require_tenant_id(session), session["user_id"]
    await db_save_user_preferences(
        {
            "user_id": user_id,
            "tenant_id": tenant_id,
            "personalization_enabled": False,
            "inferred_preferences_enabled": False,
            "preference_sources": {},
        }
    )
    return {"cleared": True, "personalization_enabled": False}


class RecommendationFeedbackRequest(BaseModel):
    trip_id: str
    trip_version_id: str
    recommendation_id: str
    rating: int = Field(ge=1, le=5)
    feedback_category: str = Field(min_length=1, max_length=48)
    comments: str | None = Field(default=None, max_length=4000)


class AIOperationalToggleRequest(BaseModel):
    flag_name: str = Field(min_length=1, max_length=128)
    enabled: bool


@app.put("/api/v1/tenant/ai-controls")
async def update_tenant_ai_control(payload: AIOperationalToggleRequest, request: Request) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    roles = {str(role).lower() for role in session.get("roles", [])}
    if not roles.intersection({"owner", "admin", "tenant_admin"}):
        raise HTTPException(status_code=403, detail="Tenant administrator role required")
    tenant_id = _require_tenant_id(session)
    try:
        await get_feature_flag_manager().set_override(
            payload.flag_name,
            payload.enabled,
            actor_id=str(session["user_id"]),
            actor_roles=roles,
            tenant_id=tenant_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503, detail="Operational control store is unavailable"
        ) from exc
    return {"flag_name": payload.flag_name, "enabled": payload.enabled, "scope": "tenant"}


@app.post("/api/v1/me/recommendation-feedback", status_code=201)
async def submit_recommendation_feedback(
    payload: RecommendationFeedbackRequest, request: Request
) -> Any:
    session = await session_manager.validate_request(request, check_csrf=True)
    user_id, tenant_id = session["user_id"], _require_tenant_id(session)
    await require_trip_permission(user_id, payload.trip_id, tenant_id, action="read")
    versions = await db_get_trip_versions(tenant_id, trip_id=payload.trip_id, replica=False)
    version = next(
        (item for item in versions if item.get("version_id") == payload.trip_version_id), None
    )
    if version is None:
        raise HTTPException(status_code=404, detail="Trip version not found")
    snapshot = version.get("snapshot_payload") or {}

    def contains_claim(value: Any) -> bool:
        if isinstance(value, dict):
            if value.get("claim_id") == payload.recommendation_id:
                return True
            return any(contains_claim(child) for child in value.values())
        if isinstance(value, list):
            return any(contains_claim(child) for child in value)
        return False

    if not contains_claim(snapshot):
        raise HTTPException(
            status_code=404, detail="Recommendation not found in the requested trip version"
        )
    with tracer.start_as_current_span("ai.feedback.persist") as feedback_span:
        feedback_span.set_attribute("ai.tenant_id", tenant_id)
        feedback_span.set_attribute("ai.user_id", str(user_id))
        feedback_span.set_attribute("ai.trip_id", payload.trip_id)
        feedback_span.set_attribute("ai.trip_version_id", payload.trip_version_id)
        feedback_span.set_attribute("ai.recommendation_id", payload.recommendation_id)
        feedback_span.set_attribute("ai.feedback.category", payload.feedback_category)
        feedback_id = await db_create_user_feedback(
            {
                "user_id": user_id,
                "tenant_id": tenant_id,
                "trip_id": payload.trip_id,
                "trip_version_id": payload.trip_version_id,
                "recommendation_id": payload.recommendation_id,
                "rating": payload.rating,
                "feedback_category": payload.feedback_category,
                "comments": payload.comments,
            }
        )
    return {
        "feedback_id": feedback_id,
        "trip_version_id": payload.trip_version_id,
        "recommendation_id": payload.recommendation_id,
    }


@app.get("/api/v1/tenant/ai-costs")
async def tenant_ai_cost_report(request: Request, since_hours: int = 24) -> Any:
    session = await session_manager.validate_request(request, check_csrf=False)
    roles = {str(role).lower() for role in session.get("roles", [])}
    if not roles.intersection({"owner", "admin", "tenant_admin"}):
        raise HTTPException(status_code=403, detail="Tenant administrator role required")
    return await db_get_ai_cost_report(
        _require_tenant_id(session), since_hours=max(1, min(8760, since_hours))
    )
