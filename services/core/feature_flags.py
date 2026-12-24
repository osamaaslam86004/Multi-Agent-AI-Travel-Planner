"""
Centralized Feature Flag Evaluation Infrastructure.
"""

import json
import logging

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
            "enable_shadow_routing",
            "enable_shadow_claim_validation",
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
        if not (
            {
                "admin",
                "platform_admin",
                "super_admin",
                "tenant_admin",
                "ops_admin",
                "security_admin",
            }
            & actor_roles
        ):
            raise PermissionError("Administrative roles required to set feature flag overrides")
        if flag_name not in allowed:
            raise ValueError(f"Flag '{flag_name}' is not in the allowlist for dynamic overrides")

        key = f"tb:ff:override:{tenant_id or 'global'}:{flag_name}"
        client = await get_redis_client()
        if client:
            try:
                prev_bytes = await client.get(key)
                if prev_bytes is not None:
                    prev_str = (
                        prev_bytes.decode() if isinstance(prev_bytes, bytes) else str(prev_bytes)
                    )
                    prev_val = "true" if prev_str.lower() == "true" else "false"
                else:
                    prev_val = (
                        "true" if await self.is_enabled(flag_name, tenant_id=tenant_id) else "false"
                    )

                audit_event = {
                    "flag": flag_name,
                    "previous_value": prev_val,
                    "new_value": "true" if enabled else "false",
                    "actor_id": actor_id,
                    "tenant_id": tenant_id or "global",
                }

                if hasattr(client, "pipeline"):
                    pipe = client.pipeline(transaction=True)
                    pipe.set(key, "true" if enabled else "false")
                    pipe.xadd(self.audit_stream, {"event": json.dumps(audit_event)})
                    await pipe.execute()
                else:
                    await client.set(key, "true" if enabled else "false")
                    await client.xadd(self.audit_stream, {"event": json.dumps(audit_event)})
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Failed to persist FF override to Redis: {exc}")

    async def is_enabled(
        self,
        flag_name: str,
        tenant_id: str | None = None,
        default: bool = True,
        strict: bool = False,
    ) -> bool:
        """Evaluate flag with fallback: dynamic Redis override > static settings > default."""
        if not hasattr(self.settings, flag_name):
            val = default
        else:
            val = getattr(self.settings, flag_name, default)
        client = await get_redis_client()
        if client:
            try:
                # 1. Tenant-specific override
                if tenant_id:
                    tenant_override = await client.get(f"tb:ff:override:{tenant_id}:{flag_name}")
                    if tenant_override is not None:
                        val_str = (
                            tenant_override.decode()
                            if isinstance(tenant_override, bytes)
                            else str(tenant_override)
                        )
                        return bool(val_str.lower() == "true")
                # 2. Global override
                global_override = await client.get(f"tb:ff:override:global:{flag_name}")
                if global_override is not None:
                    val_str = (
                        global_override.decode()
                        if isinstance(global_override, bytes)
                        else str(global_override)
                    )
                    return bool(val_str.lower() == "true")
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"Redis feature flag lookup error: {exc}")
        return bool(val)


_ff_manager: FeatureFlagManager | None = None


def get_feature_flag_manager() -> FeatureFlagManager:
    global _ff_manager
    if _ff_manager is None:
        _ff_manager = FeatureFlagManager()
    return _ff_manager
