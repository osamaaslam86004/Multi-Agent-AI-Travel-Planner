"""Durable outbox publishers for semantic-cache invalidation events."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from services.common.db import write_outbox

CACHE_INVALIDATION_STREAM = "stream:travel:cache:invalidation"


async def publish_semantic_cache_invalidation(
    event_type: str,
    *,
    tenant_id: str,
    user_id: str | None = None,
    active_prompt_version_id: str | None = None,
    provider_id: str | None = None,
    reason: str | None = None,
) -> str:
    """Persist invalidation in the transactional outbox for reliable stream delivery."""
    tenant = tenant_id.strip()
    if not tenant:
        raise ValueError("tenant_id is required for cache invalidation publication")
    payload: dict[str, Any] = {
        "tenant_id": tenant,
        "event_id": uuid.uuid4().hex,
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    for key, value in (
        ("user_id", user_id),
        ("active_prompt_version_id", active_prompt_version_id),
        ("provider_id", provider_id),
        ("reason", reason),
    ):
        if value:
            payload[key] = value
    return await write_outbox(
        tenant_id=tenant,
        correlation_id=f"cache-invalidation:{payload['event_id']}",
        stream_name=CACHE_INVALIDATION_STREAM,
        event_type=event_type,
        payload=payload,
    )


async def publish_prompt_release(tenant_id: str, active_prompt_version_id: str) -> str:
    """Publish a tenant-scoped prompt activation invalidation."""
    if not active_prompt_version_id.strip():
        raise ValueError("active_prompt_version_id is required")
    return await publish_semantic_cache_invalidation(
        "prompt.version.released",
        tenant_id=tenant_id,
        active_prompt_version_id=active_prompt_version_id,
    )


async def publish_provider_credential_rotation(tenant_id: str, provider_id: str) -> str:
    """Publish a tenant-wide purge after provider credentials rotate."""
    if not provider_id.strip():
        raise ValueError("provider_id is required")
    return await publish_semantic_cache_invalidation(
        "provider.credentials.rotated",
        tenant_id=tenant_id,
        provider_id=provider_id,
    )


async def publish_privacy_purge(
    tenant_id: str, *, user_id: str | None = None, tenant_wide: bool = False
) -> str:
    """Publish a user or tenant privacy purge with explicit scope."""
    if tenant_wide and user_id:
        raise ValueError("Tenant-wide privacy purge must not include user_id")
    if not tenant_wide and not user_id:
        raise ValueError("User privacy purge requires user_id")
    event_type = "tenant.privacy.purge_requested" if tenant_wide else "user.privacy.purge_requested"
    return await publish_semantic_cache_invalidation(
        event_type,
        tenant_id=tenant_id,
        user_id=user_id,
    )


async def enqueue_semantic_cache_invalidation(
    cursor: Any,
    event_type: str,
    *,
    tenant_id: str,
    user_id: str | None = None,
    active_prompt_version_id: str | None = None,
    provider_id: str | None = None,
    reason: str | None = None,
) -> None:
    """Insert an invalidation into the caller's transaction for atomic mutation/outbox commit."""
    tenant = tenant_id.strip()
    if not tenant:
        raise ValueError("tenant_id is required for cache invalidation publication")
    payload: dict[str, Any] = {
        "tenant_id": tenant,
        "event_id": uuid.uuid4().hex,
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    for key, value in (
        ("user_id", user_id),
        ("active_prompt_version_id", active_prompt_version_id),
        ("provider_id", provider_id),
        ("reason", reason),
    ):
        if value:
            payload[key] = value
    await cursor.execute(
        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) "
        "VALUES (%s, %s, %s, %s, %s::jsonb)",
        (
            tenant,
            f"cache-invalidation:{payload['event_id']}",
            CACHE_INVALIDATION_STREAM,
            event_type,
            json.dumps(payload),
        ),
    )
