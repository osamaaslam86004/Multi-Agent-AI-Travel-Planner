"""
Centralized Feature Flag Evaluation Infrastructure.
"""

import logging
import json
from datetime import UTC, datetime

import redis.asyncio as aioredis

from services.core.config import get_settings
from services.shared.redis_client import get_redis_client

logger = logging.getLogger("travelbrain.core.feature_flags")


class FeatureFlagManager:
    """
    Centralized Feature Flag Evaluator supporting static settings and dynamic Redis overrides.
    """

    def __init__(self) -> None:
        self.settings = get_settings().feature_flags
        self.audit_stream = "tb:ff:audit"

    async def set_override(
        self,
        flag_name: str,
        enabled: bool,
        *,
        actor_id: str,
        actor_roles: set[str],
        tenant_id: str | None = None,
    ) -> None:
        """Set an allowlisted runtime flag and append an audit event atomically."""
        allowed = {
            "enable_llm_failover", "enable_pii_redaction", "enable_circuit_breaker",
            "enable_stream_caching", "enable_mcp_integrations", "enable_experimental_agents",
        }
        roles = {role.lower() for role in actor_roles}
        if not roles.intersection({"owner", "admin", "tenant_admin"}):
            raise PermissionError("Administrative role required to change an operational toggle")
        if flag_name not in allowed:
            raise ValueError("Unknown or non-boolean operational toggle")
        if not actor_id.strip():
            raise ValueError("An authenticated actor is required")
        if tenant_id is not None and not tenant_id.strip():
            raise ValueError("tenant_id must be non-empty when supplied")

        redis_client = await get_redis_client()
        if redis_client is None:
            raise RuntimeError("Operational toggle store is unavailable")
        scope = f"tenant:{tenant_id}" if tenant_id else "global"
        key = f"tb:ff:{scope}:{flag_name}"
        previous = await redis_client.get(key)
        value = "true" if enabled else "false"
        audit = {
            "action": "toggle_changed", "flag": flag_name, "scope": scope,
            "tenant_id": tenant_id or "", "actor_id": actor_id,
            "previous_value": previous.decode() if isinstance(previous, bytes) else previous or "inherited",
            "new_value": value, "occurred_at": datetime.now(UTC).isoformat(),
        }
        pipeline = redis_client.pipeline(transaction=True)
        pipeline.set(key, value)
        pipeline.xadd(self.audit_stream, {"event": json.dumps(audit, separators=(",", ":"))})
        await pipeline.execute()

    async def is_enabled(
        self,
        flag_name: str,
        tenant_id: str | None = None,
        user_id: str | None = None,
        default: bool = False,
    ) -> bool:
        if hasattr(self.settings, flag_name):
            val = getattr(self.settings, flag_name)
            if isinstance(val, bool):
                default = val
        try:
            redis_client = await get_redis_client()
            if redis_client:
                if tenant_id:
                    tenant_val = await redis_client.get(f"tb:ff:tenant:{tenant_id}:{flag_name}")
                    if tenant_val is not None:
                        return tenant_val.lower() in ("true", "1", "yes", "on")
                global_val = await redis_client.get(f"tb:ff:global:{flag_name}")
                if global_val is not None:
                    return global_val.lower() in ("true", "1", "yes", "on")
        except (
            aioredis.RedisError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as exc:
            logger.debug(f"Failed dynamic feature flag lookup for '{flag_name}': {exc}")
        return default


_feature_flag_manager = FeatureFlagManager()


def get_feature_flag_manager() -> FeatureFlagManager:
    return _feature_flag_manager
