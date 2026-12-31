"""Event-driven cache invalidation consumer for TravelBrain AI.
Subscribes to platform events for user preference updates, prompt updates,
provider credential rotation, and privacy purges (Pillar 3 & Section 5 Gap 3).
"""

from __future__ import annotations

import logging
from typing import Any

from services.common.cache.semantic_cache import (
    SemanticCacheManager,
    create_semantic_cache_manager,
)

logger = logging.getLogger("travelbrain.cache.invalidation_consumer")


class SemanticCacheInvalidationConsumer:
    """Consumes platform events and executes corresponding semantic cache purges."""

    def __init__(self, cache_manager: SemanticCacheManager | None = None) -> None:
        self.cache_manager = cache_manager or create_semantic_cache_manager()

    async def handle_event(self, event_type: str, event_data: dict[str, Any]) -> int:
        """Process incoming CloudEvent / Redis Stream payload and run targeted cache purge."""
        tenant_id = str(event_data.get("tenant_id") or "").strip()
        user_id = str(event_data.get("user_id") or "").strip()
        event_type_lower = event_type.lower()

        purged_count = 0
        recognized_event = any(
            token in event_type_lower
            for token in (
                "user.preferences.updated",
                "prompt.updated",
                "system.prompt.updated",
                "prompt.version.released",
                "provider.credentials.rotated",
                "privacy.purge_requested",
                "tenant.privacy.purge",
                "user.privacy.purge",
            )
        )
        if recognized_event and not tenant_id:
            raise ValueError("Tenant ID is required for semantic cache invalidation events")

        if "user.preferences.updated" in event_type_lower:
            if not user_id:
                raise ValueError("User ID is required for preference invalidation events")
            purged_count = await self.cache_manager.invalidate_user(tenant_id, user_id)
            logger.info(
                "Purged %d cache entries for user %s on preference update in tenant %s",
                purged_count,
                user_id,
                tenant_id,
            )
        elif any(
            t in event_type_lower
            for t in ("prompt.updated", "system.prompt.updated", "prompt.version.released")
        ):
            active_version = str(
                event_data.get("active_prompt_version_id")
                or event_data.get("prompt_version_id")
                or ""
            ).strip()
            superseded_version = str(event_data.get("superseded_prompt_version_id") or "").strip()
            if superseded_version:
                purged_count = await self.cache_manager.invalidate_prompt_version(
                    tenant_id, superseded_version
                )
            elif active_version:
                purged_count = await self.cache_manager.invalidate_superseded_prompt_versions(
                    tenant_id, active_version
                )
            else:
                raise ValueError(
                    "Prompt invalidation event requires an active or superseded version"
                )
            logger.info(
                "Purged %d cache entries for prompt version update in tenant %s",
                purged_count,
                tenant_id,
            )
        elif "provider.credentials.rotated" in event_type_lower:
            purged_count = await self.cache_manager.invalidate_tenant(tenant_id)
            logger.info(
                "Purged %d cache entries for tenant %s on provider credential rotation",
                purged_count,
                tenant_id,
            )
        elif "tenant.privacy.purge" in event_type_lower:
            purged_count = await self.cache_manager.invalidate_tenant(tenant_id)
            logger.info(
                "Purged %d cache entries for tenant privacy purge in tenant %s",
                purged_count,
                tenant_id,
            )
        elif (
            "user.privacy.purge" in event_type_lower
            or "privacy.purge_requested" in event_type_lower
        ):
            if not user_id:
                raise ValueError("User ID is required for user privacy purge events")
            purged_count = await self.cache_manager.invalidate_user(tenant_id, user_id)
            logger.info(
                "Purged %d cache entries for user privacy purge in tenant %s",
                purged_count,
                tenant_id,
            )
        else:
            logger.debug("Ignored event type %s for cache invalidation", event_type)

        return purged_count
