"""
Centralized Feature Flag Evaluation Infrastructure.
"""

import json
import logging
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
            "enable_llm_failover",
            "enable_pii_redaction",
            "enable_circuit_breaker",
            "enable_stream_caching",
            "enable_mcp_integrations",
            "enable_experimental_agents",
            "enable_prompt_registry",
            "enable_task_model_routing",
            "enable_claim_validation",
            "enable_preference_memory",
            "enable_semantic_cache",
            "enable_model_groq",
            "enable_model_gemini",
            "enable_model_local_huggingface",
        }
        from services.common.agents.registry import DEFAULT_AGENT_REGISTRY

        allowed.update(f"enable_agent_{cap.agent_id}" for cap in DEFAULT_AGENT_REGISTRY.all())
        if (
            flag_name
            in {"enable_agent_travelbrain.synthesis", "enable_agent_travelbrain.requirements"}
            and not enabled
        ):
            raise ValueError("Required synthesis and travel-requirements agents cannot be disabled")
        if flag_name.startswith("enable_model_") and enabled:
            provider = flag_name.removeprefix("enable_model_")
            llm_settings = get_settings().llm
            if provider not in llm_settings.enabled_models:
                raise ValueError(
                    "A model excluded by the environment allowlist cannot be enabled by tenant policy"
                )
            if provider == "local_huggingface" and llm_settings.local_runtime_backend == "disabled":
                raise ValueError("The local model runtime is disabled by environment policy")
        if flag_name.startswith("enable_agent_") and enabled:
            agent_id = flag_name.removeprefix("enable_agent_")
            if agent_id in get_settings().feature_flags.disabled_agents:
                raise ValueError(
                    "An agent disabled by environment policy cannot be enabled by tenant policy"
                )
        llm_control_fields = {
            "enable_task_model_routing": "enable_task_model_routing",
            "enable_prompt_registry": "enable_prompt_registry",
            "enable_claim_validation": "enable_claim_validation",
            "enable_preference_memory": "enable_preference_memory",
        }
        if (
            enabled
            and flag_name in llm_control_fields
            and not getattr(get_settings().llm, llm_control_fields[flag_name])
        ):
            raise ValueError(
                "A control disabled by environment policy cannot be enabled by tenant policy"
            )
        if flag_name == "enable_semantic_cache" and enabled:
            raise ValueError(
                "Semantic caching is unavailable until its tenant-safe implementation is deployed"
            )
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
            "action": "toggle_changed",
            "flag": flag_name,
            "scope": scope,
            "tenant_id": tenant_id or "",
            "actor_id": actor_id,
            "previous_value": previous.decode()
            if isinstance(previous, bytes)
            else previous or "inherited",
            "new_value": value,
            "occurred_at": datetime.now(UTC).isoformat(),
        }
        pipeline = redis_client.pipeline(transaction=True)
        pipeline.set(key, value)
        pipeline.xadd(
            self.audit_stream,
            {"event": json.dumps(audit, separators=(",", ":"))},
            maxlen=10000,
            approximate=True,
        )
        await pipeline.execute()

    async def is_enabled(
        self,
        flag_name: str,
        tenant_id: str | None = None,
        user_id: str | None = None,
        default: bool = False,
        strict: bool = False,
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
                        if isinstance(tenant_val, bytes):
                            tenant_val = tenant_val.decode()
                        return tenant_val.lower() in ("true", "1", "yes", "on")
                global_val = await redis_client.get(f"tb:ff:global:{flag_name}")
                if global_val is not None:
                    if isinstance(global_val, bytes):
                        global_val = global_val.decode()
                    return global_val.lower() in ("true", "1", "yes", "on")
            elif strict:
                raise RuntimeError("Operational control store is unavailable")
        except (
            aioredis.RedisError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as exc:
            if strict:
                raise RuntimeError("Operational control store is unavailable") from exc
            logger.debug(f"Failed dynamic feature flag lookup for '{flag_name}': {exc}")
        return default


_feature_flag_manager = FeatureFlagManager()


def get_feature_flag_manager() -> FeatureFlagManager:
    return _feature_flag_manager
