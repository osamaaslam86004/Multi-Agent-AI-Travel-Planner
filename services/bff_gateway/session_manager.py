"""
Session, Anti-CSRF, Multi-Tenant Isolation, Device Trust, and FinOps Pre-Flight Budget Manager for BFF Pattern.
Includes absolute TTLs, session rotation on login, tenant-scoped Redis keys, request validation,
in-memory fallback when Redis is offline, and per-tenant pre-flight token budget enforcement.
"""

import logging
import os
import secrets
import time
from typing import Any

aioredis: Any = None
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
from fastapi import HTTPException, Request, status

from services.core.config import get_settings

logger = logging.getLogger("travelbrain.session_manager")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")
SESSION_COOKIE_NAME = "tb_session_id"
CSRF_HEADER_NAME = "x-csrf-token"
SESSION_TTL_SECONDS = 86400
DEFAULT_DAILY_TENANT_TOKEN_BUDGET = 200_000
_in_memory_sessions: dict[str, dict[str, Any]] = {}
_in_memory_revoked: set[str] = set()


class SessionManager:
    """Manages tenant-isolated sessions, revocation, CSRF, and per-tenant budgets."""

    def __init__(self, redis_url: str = REDIS_URL, password: str = REDIS_PASSWORD):
        self.redis_url = redis_url
        self.password = password or None
        self._redis: Any = None

    async def get_redis(self) -> Any:
        if aioredis is None:
            return None
        if self._redis is None:
            self._redis = aioredis.from_url(
                self.redis_url,
                password=self.password,
                encoding="utf-8",
                decode_responses=True,
            )
        try:
            await self._redis.ping()
        except (
            aioredis.RedisError,
            ConnectionError,
            OSError,
            TimeoutError,
            RuntimeError,
            AttributeError,
            ValueError,
        ):
            try:
                await self._redis.aclose()
            except (
                aioredis.RedisError,
                ConnectionError,
                OSError,
                RuntimeError,
                AttributeError,
                ValueError,
            ):
                logger.debug("Failed to close unavailable session Redis client")
            self._redis = None
        return self._redis

    @staticmethod
    def _dev_fallback_allowed() -> bool:
        settings = get_settings()
        return settings.app.environment.lower() == "development" and bool(
            settings.db.allow_dev_fallback
        )

    @staticmethod
    def _tenant_from_session_id(session_id: str) -> str:
        if not isinstance(session_id, str) or "|" not in session_id:
            raise ValueError("Session ID is missing its tenant namespace")
        tenant_id, _opaque = session_id.split("|", 1)
        if not tenant_id.strip():
            raise ValueError("Session ID has an empty tenant namespace")
        return tenant_id

    @staticmethod
    def _require_tenant(tenant_id: str | None) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip() or "|" in tenant_id:
            raise HTTPException(
                status_code=403, detail="A trusted tenant_id is required"
            )
        return tenant_id.strip()

    async def create_session(
        self,
        jwt_token: str,
        user_id: str,
        email: str,
        tenant_id: str,
        roles: list[str] | None = None,
        old_session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        refresh_token: str | None = None,
    ) -> tuple[str, str]:
        tenant_id = self._require_tenant(tenant_id)
        r = await self.get_redis()
        if r is None and not self._dev_fallback_allowed():
            raise HTTPException(
                status_code=503, detail="Distributed session storage unavailable"
            )
        if old_session_id:
            try:
                await self.destroy_session(old_session_id)
            except ValueError:
                # Legacy pre-tenant-namespace cookies are already invalid and are not read.
                pass
        session_id = f"{tenant_id}|sess_{secrets.token_hex(24)}"
        csrf_token = secrets.token_urlsafe(32)
        now = time.time()
        session_data = {
            "session_id": session_id,
            "jwt": jwt_token,
            "refresh_token": refresh_token or "",
            "user_id": user_id,
            "email": email,
            "tenant_id": tenant_id,
            "roles": ",".join(roles or ["traveler"]),
            "csrf_token": csrf_token,
            "created_at": str(now),
            "expires_at": str(now + SESSION_TTL_SECONDS),
        }
        _in_memory_sessions[session_id] = session_data
        if r:
            session_key = f"tenant:{tenant_id}:auth:session:{session_id}"
            user_idx_key = f"tenant:{tenant_id}:auth:user_sessions:{user_id}"
            try:
                await r.hset(session_key, mapping=session_data)
                await r.expire(session_key, SESSION_TTL_SECONDS)
                await r.sadd(user_idx_key, session_id)
                await r.expire(user_idx_key, SESSION_TTL_SECONDS)
            except Exception as exc:
                raise HTTPException(
                    status_code=503, detail="Distributed session storage unavailable"
                ) from exc
        return session_id, csrf_token

    async def get_session(
        self, session_id: str, tenant_id: str | None = None
    ) -> dict[str, str] | None:
        try:
            session_tenant = self._tenant_from_session_id(session_id)
        except ValueError:
            return None
        if tenant_id and tenant_id != "default" and tenant_id != session_tenant:
            return None
        if session_id in _in_memory_revoked:
            return None
        r = await self.get_redis()
        if r is None:
            if not self._dev_fallback_allowed():
                raise HTTPException(
                    status_code=503, detail="Distributed session storage unavailable"
                )
            data = _in_memory_sessions.get(session_id)
        else:
            key = f"tenant:{session_tenant}:auth:session:{session_id}"
            try:
                data = await r.hgetall(key)
            except Exception as exc:
                raise HTTPException(
                    status_code=503, detail="Distributed session lookup unavailable"
                ) from exc
        if not data or data.get("tenant_id") != session_tenant:
            return None
        if time.time() > float(data.get("expires_at", 0)):
            await self.destroy_session(session_id, tenant_id=session_tenant)
            return None
        return data

    async def destroy_session(
        self, session_id: str, tenant_id: str | None = None
    ) -> None:
        session_tenant = self._tenant_from_session_id(session_id)
        if tenant_id and tenant_id != "default" and tenant_id != session_tenant:
            raise HTTPException(status_code=403, detail="Session tenant mismatch")
        _in_memory_revoked.add(session_id)
        data = _in_memory_sessions.pop(session_id, None)
        r = await self.get_redis()
        if r is None and not self._dev_fallback_allowed():
            raise HTTPException(
                status_code=503, detail="Distributed session revocation unavailable"
            )
        if r:
            key = f"tenant:{session_tenant}:auth:session:{session_id}"
            try:
                stored = await r.hgetall(key)
                user_id = (stored or data or {}).get("user_id")
                await r.delete(key)
                if user_id:
                    await r.srem(
                        f"tenant:{session_tenant}:auth:user_sessions:{user_id}",
                        session_id,
                    )
            except Exception as exc:
                raise HTTPException(
                    status_code=503, detail="Distributed session revocation unavailable"
                ) from exc

    async def validate_request(
        self, request: Request, tenant_id: str | None = None, check_csrf: bool = True
    ) -> dict[str, str]:
        session_id = request.cookies.get(SESSION_COOKIE_NAME)
        if not session_id:
            auth_hdr = request.headers.get("Authorization")
            if auth_hdr and auth_hdr.startswith("Bearer "):
                session_id = auth_hdr.split(" ", 1)[1]
        if not session_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required. Missing session cookie.",
            )
        session_data = await self.get_session(session_id, tenant_id=tenant_id)
        if not session_data or "user_id" not in session_data:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has expired or is invalid",
            )
        session_tenant = self._require_tenant(session_data.get("tenant_id"))
        r = await self.get_redis()
        if r is None and not self._dev_fallback_allowed():
            raise HTTPException(
                status_code=503, detail="Distributed session validation unavailable"
            )
        if r:
            try:
                import hashlib

                sid_digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
                if await r.get(
                    f"tenant:{session_tenant}:auth:revoked:sid:{sid_digest}"
                ):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session has been revoked",
                    )
                user_id = session_data["user_id"]
                tokens_valid_after = await r.get(
                    f"tenant:{session_tenant}:auth:user_tokens_valid_after:{user_id}"
                )
                if tokens_valid_after and float(
                    session_data.get("created_at", 0)
                ) < float(tokens_valid_after):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session invalidated due to user logout-all",
                    )
                user_status = await r.get(
                    f"tenant:{session_tenant}:auth:user_status:{user_id}"
                )
                if user_status and user_status.lower() in (
                    "suspended",
                    "deactivated",
                    "deleted",
                ):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail=f"Account status is {user_status}. Access revoked",
                    )
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(
                    status_code=503, detail="Distributed session validation unavailable"
                ) from exc
        if check_csrf and request.method in ("POST", "PUT", "DELETE", "PATCH"):
            client_csrf = request.headers.get(CSRF_HEADER_NAME)
            if not client_csrf or client_csrf != session_data.get("csrf_token"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Anti-CSRF verification failed",
                )
        return session_data

    async def revoke_session(
        self, session_id: str, tenant_id: str | None = None
    ) -> bool:
        await self.destroy_session(session_id, tenant_id=tenant_id)
        return True

    async def list_user_sessions(
        self, user_id: str, tenant_id: str, include_tokens: bool = False
    ) -> list[dict[str, Any]]:
        tenant_id = self._require_tenant(tenant_id)
        r = await self.get_redis()
        if r is None:
            if not self._dev_fallback_allowed():
                raise HTTPException(
                    status_code=503, detail="Distributed session storage unavailable"
                )
            output = []
            for session in _in_memory_sessions.values():
                if (
                    session.get("user_id") != user_id
                    or session.get("tenant_id") != tenant_id
                ):
                    continue
                data = session.copy()
                if not include_tokens:
                    data.pop("jwt", None)
                    data.pop("refresh_token", None)
                data.pop("csrf_token", None)
                output.append(data)
            return output
        index = f"tenant:{tenant_id}:auth:user_sessions:{user_id}"
        output = []
        for sid in await r.smembers(index):
            data = await r.hgetall(f"tenant:{tenant_id}:auth:session:{sid}")
            if data and data.get("user_id") == user_id:
                if not include_tokens:
                    data.pop("jwt", None)
                    data.pop("refresh_token", None)
                data.pop("csrf_token", None)
                output.append(data)
        return output

    async def logout_user_all_devices(self, user_id: str, tenant_id: str) -> int:
        tenant_id = self._require_tenant(tenant_id)
        r = await self.get_redis()
        if r is None and not self._dev_fallback_allowed():
            raise HTTPException(
                status_code=503, detail="Distributed session storage unavailable"
            )
        index = f"tenant:{tenant_id}:auth:user_sessions:{user_id}"
        if r:
            session_ids = await r.smembers(index)
            for sid in session_ids:
                await r.delete(f"tenant:{tenant_id}:auth:session:{sid}")
            await r.delete(index)
        else:
            session_ids = [
                sid
                for sid, data in _in_memory_sessions.items()
                if data.get("user_id") == user_id and data.get("tenant_id") == tenant_id
            ]
            for sid in session_ids:
                _in_memory_sessions.pop(sid, None)
                _in_memory_revoked.add(sid)
        await self._set_user_tokens_valid_after(user_id, tenant_id)
        return len(session_ids)

    async def _set_user_tokens_valid_after(self, user_id: str, tenant_id: str) -> None:
        r = await self.get_redis()
        if r is None and not self._dev_fallback_allowed():
            raise HTTPException(
                status_code=503, detail="Distributed revocation state unavailable"
            )
        if r:
            await r.set(
                f"tenant:{tenant_id}:auth:user_tokens_valid_after:{user_id}",
                str(time.time()),
                ex=86400 * 30,
            )

    async def check_tenant_budget(
        self,
        tenant_id: str,
        estimated_tokens: int = 1000,
        daily_limit_tokens: int = DEFAULT_DAILY_TENANT_TOKEN_BUDGET,
    ) -> tuple[bool, int]:
        tenant_id = self._require_tenant(tenant_id)
        r = await self.get_redis()
        if r is None:
            if not self._dev_fallback_allowed():
                raise HTTPException(
                    status_code=503, detail="Distributed rate/budget state unavailable"
                )
            return True, 0
        current_str = await r.get(f"tenant:{tenant_id}:budget")
        current = int(current_str) if current_str else 0
        if current + estimated_tokens > daily_limit_tokens:
            return False, current
        return True, current

    async def check_rate_limit(
        self,
        client_identifier: str,
        tenant_id: str,
        max_requests: int = 60,
        window_seconds: int = 60,
    ) -> bool:
        tenant_id = self._require_tenant(tenant_id)
        r = await self.get_redis()
        if r is None:
            if not self._dev_fallback_allowed():
                raise HTTPException(
                    status_code=503, detail="Distributed rate-limit state unavailable"
                )
            return True
        now = time.time()
        key = f"tenant:{tenant_id}:ratelimit:{client_identifier}"
        pipeline = r.pipeline()
        pipeline.zremrangebyscore(key, 0, now - window_seconds)
        pipeline.zadd(key, {f"{now}-{secrets.token_hex(4)}": now})
        pipeline.zcard(key)
        pipeline.expire(key, window_seconds)
        results = await pipeline.execute()
        return bool(results[2] <= max_requests)
