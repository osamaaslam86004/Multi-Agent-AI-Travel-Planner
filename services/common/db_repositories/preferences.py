"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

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
                        "budget_tier, dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb) "
                        "ON CONFLICT (user_id) DO UPDATE SET "
                        "preferred_currency = EXCLUDED.preferred_currency, preferred_pace = EXCLUDED.preferred_pace, "
                        "budget_tier = EXCLUDED.budget_tier, dietary_restrictions = EXCLUDED.dietary_restrictions, "
                        "preferred_airlines = EXCLUDED.preferred_airlines, preferred_hotel_chains = EXCLUDED.preferred_hotel_chains, "
                        "accessibility_needs = EXCLUDED.accessibility_needs, updated_at = NOW();",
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
                        ),
                    )
                return
    _in_memory_db["user_preferences"][user_id] = prefs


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
                        "dietary_restrictions, preferred_airlines, preferred_hotel_chains, accessibility_needs, created_at, updated_at "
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
                        }
                    return None
    pref = _in_memory_db["user_preferences"].get(user_id)
    if pref and pref.get("tenant_id", "default") == tenant_id:
        return cast(dict[str, Any], pref)
    return None
