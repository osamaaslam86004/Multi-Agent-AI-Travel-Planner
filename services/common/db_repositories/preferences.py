"""Bounded-context persistence repository for user preferences and tenant hard-constraint policies.
Compatibility exports live in services.common.db.
"""

import json
import logging
import uuid
from typing import Any, cast

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")
# Initialize in-memory collection if missing
if "tenant_policies" not in _in_memory_db:
    _in_memory_db["tenant_policies"] = {}


async def db_delete_user_preferences(user_id: str, tenant_id: str = "default") -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM user_preferences WHERE user_id = %s AND tenant_id = %s",
                        (user_id, tenant_id),
                    )
                    deleted = cur.rowcount > 0
                    if deleted:
                        await cur.execute(
                            "INSERT INTO user_preference_audit (audit_id, tenant_id, user_id, action, changed_fields) "
                            "VALUES (%s, %s, %s, 'DELETE', '[\"all\"]'::jsonb)",
                            (f"pa_{uuid.uuid4().hex[:16]}", tenant_id, user_id),
                        )
                        from services.common.cache.invalidation_events import (
                            enqueue_semantic_cache_invalidation,
                        )

                        await enqueue_semantic_cache_invalidation(
                            cur,
                            "user.preferences.updated",
                            tenant_id=tenant_id,
                            user_id=user_id,
                            reason="preferences_deleted",
                        )
                return bool(deleted)
    prefs = _in_memory_db["user_preferences"].get(user_id)
    if prefs and prefs.get("tenant_id", "default") == tenant_id:
        del _in_memory_db["user_preferences"][user_id]
        _in_memory_db.setdefault("user_preference_audit", []).append(
            {
                "audit_id": f"pa_{uuid.uuid4().hex[:16]}",
                "tenant_id": tenant_id,
                "user_id": user_id,
                "action": "DELETE",
                "changed_fields": ["all"],
            }
        )
        from services.common.cache.invalidation_events import publish_semantic_cache_invalidation

        await publish_semantic_cache_invalidation(
            "user.preferences.updated",
            tenant_id=tenant_id,
            user_id=user_id,
            reason="preferences_deleted",
        )
        return True
    return False


async def db_save_user_preferences(prefs: dict[str, Any]) -> None:
    pref_id = prefs.get("preference_id") or f"pref_{uuid.uuid4().hex[:12]}"
    user_id = prefs["user_id"]
    tenant_id = prefs.get("tenant_id", "default")
    currency = prefs.get("preferred_currency", "USD")
    pace = prefs.get("preferred_pace", "moderate")
    budget = prefs.get("budget_tier", "mid_range")
    dietary = json.dumps(prefs.get("dietary_restrictions", []))
    airlines = json.dumps(prefs.get("preferred_airlines", []))
    hotels = json.dumps(prefs.get("preferred_hotel_chains", []))
    accessibility = json.dumps(prefs.get("accessibility_needs", []))
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_preferences (preference_id, user_id, tenant_id, preferred_currency, preferred_pace, "
                        "budget_tier, dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs, "
                        "personalization_enabled, inferred_preferences_enabled, preference_sources, preference_scope, preference_confirmed, "
                        "additional_preferences, preference_weights, preference_expirations) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb) "
                        "ON CONFLICT (user_id) DO UPDATE SET "
                        "preferred_currency = EXCLUDED.preferred_currency, preferred_pace = EXCLUDED.preferred_pace, "
                        "budget_tier = EXCLUDED.budget_tier, dietary_restrictions = EXCLUDED.dietary_restrictions, "
                        "preferred_airlines = EXCLUDED.preferred_airlines, preferred_hotel_chains = EXCLUDED.preferred_hotel_chains, "
                        "accessibility_needs = EXCLUDED.accessibility_needs, personalization_enabled = EXCLUDED.personalization_enabled, "
                        "inferred_preferences_enabled = EXCLUDED.inferred_preferences_enabled, preference_sources = EXCLUDED.preference_sources, "
                        "preference_scope = EXCLUDED.preference_scope, preference_confirmed = EXCLUDED.preference_confirmed, "
                        "additional_preferences = EXCLUDED.additional_preferences, "
                        "preference_weights = EXCLUDED.preference_weights, "
                        "preference_expirations = EXCLUDED.preference_expirations, updated_at = NOW();",
                        (
                            pref_id,
                            user_id,
                            tenant_id,
                            currency,
                            pace,
                            budget,
                            dietary,
                            airlines,
                            hotels,
                            accessibility,
                            bool(prefs.get("personalization_enabled", False)),
                            bool(prefs.get("inferred_preferences_enabled", False)),
                            json.dumps(prefs.get("preference_sources", {})),
                            prefs.get("preference_scope", "user"),
                            bool(prefs.get("preference_confirmed", True)),
                            json.dumps(prefs.get("additional_preferences", {})),
                            json.dumps(prefs.get("preference_weights", {})),
                            json.dumps(prefs.get("preference_expirations", {})),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO user_preference_audit (audit_id, tenant_id, user_id, action, changed_fields) VALUES (%s, %s, %s, 'UPSERT', %s::jsonb)",
                        (
                            f"pa_{uuid.uuid4().hex[:16]}",
                            tenant_id,
                            user_id,
                            json.dumps(sorted(prefs.keys() - {"user_id", "tenant_id"})),
                        ),
                    )
                    from services.common.cache.invalidation_events import (
                        enqueue_semantic_cache_invalidation,
                    )

                    await enqueue_semantic_cache_invalidation(
                        cur,
                        "user.preferences.updated",
                        tenant_id=tenant_id,
                        user_id=user_id,
                        reason="preferences_updated",
                    )
                return
    _in_memory_db["user_preferences"][user_id] = dict(
        prefs, preference_id=pref_id, tenant_id=tenant_id
    )
    from services.common.cache.invalidation_events import publish_semantic_cache_invalidation

    await publish_semantic_cache_invalidation(
        "user.preferences.updated",
        tenant_id=tenant_id,
        user_id=user_id,
        reason="preferences_updated",
    )


async def db_get_user_preferences(
    user_id: str, tenant_id: str = "default"
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT preference_id, user_id, tenant_id, preferred_currency, preferred_pace, budget_tier, "
                        "dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs, created_at, updated_at, "
                        "personalization_enabled, inferred_preferences_enabled, preference_sources, preference_scope, preference_confirmed, additional_preferences, "
                        "preference_weights, preference_expirations "
                        "FROM user_preferences WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "preference_id": row[0],
                            "user_id": row[1],
                            "tenant_id": row[2],
                            "preferred_currency": row[3],
                            "preferred_pace": row[4],
                            "budget_tier": row[5],
                            "dietary_restrictions": json.loads(row[6])
                            if isinstance(row[6], str)
                            else row[6],
                            "preferred_airlines": json.loads(row[7])
                            if isinstance(row[7], str)
                            else row[7],
                            "preferred_hotel_chains": json.loads(row[8])
                            if isinstance(row[8], str)
                            else row[8],
                            "accessibility_needs": json.loads(row[9])
                            if isinstance(row[9], str)
                            else row[9],
                            "created_at": str(row[10]) if row[10] else None,
                            "updated_at": str(row[11]) if row[11] else None,
                            "personalization_enabled": bool(row[12]),
                            "inferred_preferences_enabled": bool(row[13]),
                            "preference_sources": json.loads(row[14])
                            if isinstance(row[14], str)
                            else row[14],
                            "preference_scope": row[15],
                            "preference_confirmed": bool(row[16]),
                            "additional_preferences": json.loads(row[17])
                            if isinstance(row[17], str)
                            else row[17],
                            "preference_weights": json.loads(row[18])
                            if isinstance(row[18], str)
                            else row[18],
                            "preference_expirations": json.loads(row[19])
                            if isinstance(row[19], str)
                            else row[19],
                        }
                    return None
    pref = _in_memory_db["user_preferences"].get(user_id)
    if pref and pref.get("tenant_id", "default") == tenant_id:
        return cast(dict[str, Any], pref)
    return None


# ---------------------------------------------------------------------------
# Tenant Hard-Constraint Policy Subsystem
# ---------------------------------------------------------------------------
async def db_get_tenant_policy(tenant_id: str = "default") -> dict[str, Any] | None:
    """Retrieve tenant-specific hard constraint policy."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT policy_data FROM tenant_policies WHERE tenant_id = %s;",
                        (tenant_id,),
                    )
                    row = await cur.fetchone()
                    if row and row[0]:
                        raw = row[0]
                        return (
                            json.loads(raw) if isinstance(raw, str) else cast(dict[str, Any], raw)
                        )
                    return None
    policy = _in_memory_db.get("tenant_policies", {}).get(tenant_id)
    if policy:
        return cast(dict[str, Any], policy)
    return None


async def db_save_tenant_policy(tenant_id: str, policy: dict[str, Any]) -> None:
    """Save or update tenant-specific hard constraint policy."""
    policy_data_str = json.dumps(policy)
    policy_id = f"pol_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO tenant_policies (tenant_id, policy_id, policy_data) "
                        "VALUES (%s, %s, %s::jsonb) "
                        "ON CONFLICT (tenant_id) DO UPDATE SET "
                        "policy_data = EXCLUDED.policy_data, updated_at = NOW();",
                        (tenant_id, policy_id, policy_data_str),
                    )
                return
    _in_memory_db.setdefault("tenant_policies", {})[tenant_id] = dict(policy)


async def db_delete_tenant_policy(tenant_id: str) -> bool:
    """Delete tenant-specific hard constraint policy."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM tenant_policies WHERE tenant_id = %s;",
                        (tenant_id,),
                    )
                    return bool(cur.rowcount and cur.rowcount > 0)
    if tenant_id in _in_memory_db.get("tenant_policies", {}):
        del _in_memory_db["tenant_policies"][tenant_id]
        return True
    return False
