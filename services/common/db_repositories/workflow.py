"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
from datetime import UTC, datetime
from typing import Any, cast

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


async def db_is_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> bool:
    """
    Checks consumer idempotency ledger for processed events (Gap H).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT 1 FROM processed_events WHERE event_id = %s AND tenant_id = %s AND consumer_group = %s;",
                        (event_id, tenant_id, consumer_group),
                    )
                    return (await cur.fetchone()) is not None
    return False


async def db_mark_event_processed(
    tenant_id: str, event_id: str, consumer_group: str
) -> bool:
    """
    Records event processing in consumer idempotency ledger (Gap H).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO processed_events (event_id, tenant_id, consumer_group, processed_at) VALUES (%s, %s, %s, NOW()) ON CONFLICT (tenant_id, event_id, consumer_group) DO NOTHING;",
                        (event_id, tenant_id, consumer_group),
                    )
                    return True
    return True


async def db_is_workflow_cancelled(
    tenant_id: str, correlation_id: str, replica: bool = False
) -> bool:
    """Checks if a trip or workflow attempt has been cancelled in PostgreSQL (Gap F / Section 6.5)."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=False) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT status FROM trips WHERE (correlation_id = %s OR active_correlation_id = %s OR trip_id = %s) AND tenant_id = %s;",
                        (correlation_id, correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if row and row[0] == "CANCELLED":
                        return True
                    await cur.execute(
                        "SELECT status FROM trip_workflow_attempts WHERE correlation_id = %s AND tenant_id = %s ORDER BY created_at DESC LIMIT 1;",
                        (correlation_id, tenant_id),
                    )
                    row2 = await cur.fetchone()
                    return bool(row2 and row2[0] == "CANCELLED")
    for trip in _in_memory_db.get("trips", {}).values():
        if (
            trip.get("tenant_id") == tenant_id
            and (
                trip.get("correlation_id") == correlation_id
                or trip.get("active_correlation_id") == correlation_id
                or trip.get("last_cancelled_correlation_id") == correlation_id
                or trip.get("trip_id") == correlation_id
            )
            and trip.get("status") == "CANCELLED"
        ):
            return True
    return False


async def db_is_workflow_current(
    tenant_id: str, trip_id: str, correlation_id: str, replica: bool = False
) -> bool:
    """Checks the durable primary workflow fence; missing/mismatched state is never current."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=False) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT status, active_correlation_id FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    status, active_cid = row[0], row[1]
                    if (
                        status not in ("PLANNING", "EDITING")
                        or active_cid != correlation_id
                    ):
                        return False
                    await cur.execute(
                        "SELECT status FROM trip_workflow_attempts WHERE correlation_id = %s AND trip_id = %s AND tenant_id = %s ORDER BY created_at DESC LIMIT 1;",
                        (correlation_id, trip_id, tenant_id),
                    )
                    attempt = await cur.fetchone()
                    return bool(attempt and attempt[0] in ("QUEUED", "RUNNING"))
    # The only permitted no-database path is explicitly enabled development fallback.
    for trip in _in_memory_db.get("trips", {}).values():
        if trip.get("tenant_id") == tenant_id and (
            trip.get("trip_id") == trip_id or trip.get("correlation_id") == trip_id
        ):
            return (
                trip.get("status") in ("PLANNING", "EDITING")
                and trip.get("active_correlation_id") == correlation_id
            )
    return False


async def db_get_workflow_attempt(
    tenant_id: str,
    correlation_id: str,
) -> dict[str, Any] | None:
    """Retrieves the latest workflow attempt record for a trip or correlation ID (Section 6.1)."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                               workflow_mode, status, requested_domains, domain_states, attempt_number,
                               started_at, deadline_at, completed_at, cancelled_at, last_heartbeat_at,
                               error_code, error_message, created_by, created_at, updated_at
                        FROM trip_workflow_attempts
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s
                        ORDER BY created_at DESC LIMIT 1;
                        """,
                        (correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if row:
                        req_doms = row[7]
                        if isinstance(req_doms, str):
                            try:
                                req_doms = json.loads(req_doms)
                            except (json.JSONDecodeError, TypeError):
                                req_doms = []
                        dom_states = row[8]
                        if isinstance(dom_states, str):
                            try:
                                dom_states = json.loads(dom_states)
                            except (json.JSONDecodeError, TypeError):
                                dom_states = {}
                        return {
                            "attempt_id": row[0],
                            "tenant_id": row[1],
                            "trip_id": row[2],
                            "correlation_id": row[3],
                            "idempotency_key": row[4],
                            "workflow_mode": row[5],
                            "status": row[6],
                            "requested_domains": req_doms or [],
                            "domain_states": dom_states or {},
                            "attempt_number": row[9] or 1,
                            "started_at": str(row[10]) if row[10] else None,
                            "deadline_at": str(row[11]) if row[11] else None,
                            "completed_at": str(row[12]) if row[12] else None,
                            "cancelled_at": str(row[13]) if row[13] else None,
                            "last_heartbeat_at": str(row[14]) if row[14] else None,
                            "error_code": row[15],
                            "error_message": row[16],
                            "created_by": row[17],
                            "created_at": str(row[18]) if row[18] else None,
                            "updated_at": str(row[19]) if row[19] else None,
                        }
                    return None
    # In-memory fallback
    for att in reversed(_in_memory_db.get("trip_workflow_attempts", [])):
        if (
            att.get("correlation_id") == correlation_id
            or att.get("trip_id") == correlation_id
        ) and att.get("tenant_id") == tenant_id:
            return cast(dict[str, Any], att)
    return None


async def db_update_domain_attempt_state(
    tenant_id: str,
    correlation_id: str,
    domain: str,
    status: str,
    attempt_count: int | None = None,
    error_code: str | None = None,
    retryable: bool = True,
) -> bool:
    """Updates domain_states JSONB payload in trip_workflow_attempts (Section 6.1)."""
    pool = await init_db_pool()
    now_iso = datetime.now(UTC).isoformat()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT domain_states FROM trip_workflow_attempts
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (correlation_id, correlation_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    dom_states: dict[str, Any] = {}
                    if row and row[0]:
                        dom_states = (
                            row[0] if isinstance(row[0], dict) else json.loads(row[0])
                        )
                    curr_d_state = dom_states.get(domain, {})
                    prev_count = (
                        curr_d_state.get("attempt_count", 0)
                        if isinstance(curr_d_state, dict)
                        else 0
                    )
                    eff_count = (
                        attempt_count
                        if attempt_count is not None
                        else (
                            prev_count + 1
                            if status in ("RUNNING", "QUEUED")
                            else max(prev_count, 1)
                        )
                    )
                    new_d_state = {
                        "status": status,
                        "attempt_count": eff_count,
                        "started_at": (
                            curr_d_state.get("started_at")
                            if isinstance(curr_d_state, dict)
                            else None
                        )
                        or (now_iso if status in ("RUNNING", "QUEUED") else None),
                        "completed_at": now_iso
                        if status in ("COMPLETED", "FAILED")
                        else (
                            curr_d_state.get("completed_at")
                            if isinstance(curr_d_state, dict)
                            else None
                        ),
                        "last_error_code": error_code
                        if error_code is not None
                        else (
                            curr_d_state.get("last_error_code")
                            if isinstance(curr_d_state, dict)
                            else None
                        ),
                        "retryable": retryable,
                        "updated_at": now_iso,
                    }
                    dom_states[domain] = new_d_state
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET domain_states = %s::jsonb,
                            last_heartbeat_at = NOW(),
                            updated_at = NOW()
                        WHERE (correlation_id = %s OR trip_id = %s) AND tenant_id = %s;
                        """,
                        (
                            json.dumps(dom_states),
                            correlation_id,
                            correlation_id,
                            tenant_id,
                        ),
                    )
                    return True
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if (
            att.get("correlation_id") == correlation_id
            or att.get("trip_id") == correlation_id
        ) and att.get("tenant_id") == tenant_id:
            dom_states = att.get("domain_states", {})
            curr_d = dom_states.get(domain, {})
            prev_cnt = curr_d.get("attempt_count", 0) if isinstance(curr_d, dict) else 0
            eff_cnt = (
                attempt_count
                if attempt_count is not None
                else (
                    prev_cnt + 1
                    if status in ("RUNNING", "QUEUED")
                    else max(prev_cnt, 1)
                )
            )
            dom_states[domain] = {
                "status": status,
                "attempt_count": eff_cnt,
                "started_at": (
                    curr_d.get("started_at") if isinstance(curr_d, dict) else None
                )
                or (now_iso if status in ("RUNNING", "QUEUED") else None),
                "completed_at": now_iso
                if status in ("COMPLETED", "FAILED")
                else (curr_d.get("completed_at") if isinstance(curr_d, dict) else None),
                "last_error_code": error_code
                if error_code is not None
                else (
                    curr_d.get("last_error_code") if isinstance(curr_d, dict) else None
                ),
                "retryable": retryable,
                "updated_at": now_iso,
            }
            att["domain_states"] = dom_states
            att["last_heartbeat_at"] = now_iso
            return True
    return False


# Backward-compatible aliases retained from the original persistence module.
workflow_is_cancelled = db_is_workflow_cancelled
workflow_is_current = db_is_workflow_current
