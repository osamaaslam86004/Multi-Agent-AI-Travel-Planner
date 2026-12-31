"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from services.common.agents.planner import AgentPlanner
from services.common.agents.registry import DEFAULT_AGENT_REGISTRY
from services.common.db_repositories._dispatch import (
    db_create_trip_version,
    db_get_workflow_attempt,
    get_trip_by_id,
)
from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)
from services.common.telemetry import get_tracer
from services.core.config import get_settings
from services.core.feature_flags import get_feature_flag_manager

try:
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
except ImportError:
    TraceContextTextMapPropagator = None  # type: ignore[assignment,misc]
from services.shared.exceptions import TripStateConflictError

logger = logging.getLogger("travelbrain.db")
tracer = get_tracer("travelbrain.trip_lifecycle")


ALLOWED_TRIP_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"PLANNING", "CANCELLED", "ARCHIVED"},
    "PLANNING": {"PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
    "PARTIAL": {"PLANNING", "EDITING", "ARCHIVED"},
    "COMPLETED": {"EDITING", "PLANNING", "ARCHIVED"},
    "EDITING": {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"},
    "FAILED": {"PLANNING", "EDITING", "ARCHIVED"},
    "CANCELLED": {"PLANNING", "ARCHIVED"},
    "ARCHIVED": {"DRAFT", "PARTIAL", "COMPLETED", "FAILED", "CANCELLED"},
}


async def transition_trip(
    tenant_id: str,
    trip_id: str,
    expected_status: str | list[str] | set[str] | None = None,
    new_status: str | None = None,
    actor_user_id: str = "system",
    correlation_id: str | None = None,
    event_type: str = "com.travelbrain.trip.status_changed.v1",
    event_payload: dict[str, Any] | None = None,
    archived_from_status: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    conn: Any = None,
    *,
    from_statuses: list[str] | set[str] | str | None = None,
    to_status: str | None = None,
    active_correlation_id: str | None = None,
    actor_id: str | None = None,
    outbox_stream: str | None = None,
    outbox_event_type: str | None = None,
    version_summary: str | None = None,
    version_source_kind: str | None = None,
) -> dict[str, Any]:
    """Atomic compare-and-swap (CAS) transition for persistent trip lifecycle state machine.
    Enforces ALLOWED_TRIP_TRANSITIONS matrix, updates lifecycle fields and timestamps,
    and appends trip_events and outbox records atomically in the same PostgreSQL transaction.
    """
    target_new_status = new_status or to_status
    if not target_new_status:
        raise ValueError("new_status (or to_status) is required for trip transition")
    raw_expected = expected_status if expected_status is not None else from_statuses
    if isinstance(raw_expected, str):
        source_states = [raw_expected]
    elif isinstance(raw_expected, (list, set, tuple)):
        source_states = list(raw_expected)
    else:
        source_states = list(ALLOWED_TRIP_TRANSITIONS.keys())
    # Validate against state transition matrix
    invalid_sources = [
        s for s in source_states if target_new_status not in ALLOWED_TRIP_TRANSITIONS.get(s, set())
    ]
    if invalid_sources:
        raise ValueError(f"Invalid trip transition from {source_states} to '{target_new_status}'")
    target_correlation_id = correlation_id or active_correlation_id
    target_actor = actor_id if actor_id is not None else actor_user_id
    payload = event_payload or {}
    pool = await init_db_pool()
    if pool is not None:

        async def _exec_transition(c: Any) -> dict[str, Any]:
            async with c.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE trips
                    SET status = %s,
                        updated_at = NOW(),
                        updated_by = %s,
                        lock_version = lock_version + 1,
                        planning_attempt_count = CASE WHEN %s = 'PLANNING' THEN planning_attempt_count + 1 ELSE planning_attempt_count END,
                        active_correlation_id = CASE
                            WHEN %s = 'PLANNING' THEN COALESCE(%s, active_correlation_id)
                            WHEN %s IN ('COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED') THEN NULL
                            ELSE active_correlation_id
                        END,
                        archived_from_status = CASE
                            WHEN %s = 'ARCHIVED' THEN COALESCE(%s, status)
                            WHEN %s IN ('DRAFT', 'PLANNING', 'PARTIAL', 'COMPLETED', 'FAILED', 'CANCELLED') THEN NULL
                            ELSE archived_from_status
                        END,
                        planning_started_at = CASE WHEN %s = 'PLANNING' THEN NOW() ELSE planning_started_at END,
                        planning_completed_at = CASE WHEN %s IN ('COMPLETED', 'PARTIAL') THEN NOW() ELSE planning_completed_at END,
                        last_failed_at = CASE WHEN %s = 'FAILED' THEN NOW() ELSE last_failed_at END,
                        cancelled_at = CASE WHEN %s = 'CANCELLED' THEN NOW() ELSE cancelled_at END,
                        archived_at = CASE WHEN %s = 'ARCHIVED' THEN NOW() ELSE archived_at END,
                        last_error_code = CASE WHEN %s = 'FAILED' THEN %s ELSE last_error_code END,
                        last_error_message = CASE WHEN %s = 'FAILED' THEN %s ELSE last_error_message END
                    WHERE (trip_id = %s OR correlation_id = %s)
                      AND tenant_id = %s
                      AND status = ANY(%s)
                      AND deleted_at IS NULL
                    RETURNING trip_id, tenant_id, user_id, correlation_id, active_correlation_id, user_query, status, lock_version, created_at, updated_at;
                    """,
                    (
                        target_new_status,
                        target_actor,
                        target_new_status,
                        target_new_status,
                        target_correlation_id,
                        target_new_status,
                        target_new_status,
                        archived_from_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        target_new_status,
                        error_code,
                        target_new_status,
                        error_message,
                        trip_id,
                        trip_id,
                        tenant_id,
                        source_states,
                    ),
                )
                row = await cur.fetchone()
                if not row:
                    raise TripStateConflictError(
                        f"Trip '{trip_id}' state changed or transition precondition failed "
                        f"(expected state in {source_states}, target '{target_new_status}')"
                    )
                t_dict = {
                    "trip_id": row[0],
                    "tenant_id": row[1],
                    "user_id": row[2],
                    "correlation_id": row[3],
                    "active_correlation_id": row[4],
                    "user_query": row[5],
                    "status": row[6],
                    "lock_version": row[7],
                    "created_at": str(row[8]),
                    "updated_at": str(row[9]),
                }
                # Record status change event in trip_events table
                evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                event_data = {
                    **payload,
                    "trip_id": t_dict["trip_id"],
                    "from_statuses": source_states,
                    "to_status": target_new_status,
                    "actor_user_id": target_actor,
                }
                await cur.execute(
                    """
                    INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                    VALUES (%s, %s, %s, %s, %s::jsonb);
                    """,
                    (
                        evt_id,
                        tenant_id,
                        t_dict["active_correlation_id"] or t_dict["correlation_id"] or trip_id,
                        event_type,
                        json.dumps(event_data),
                    ),
                )
                if outbox_stream or outbox_event_type:
                    ob_stream = outbox_stream or "stream:travel:trip:events"
                    ob_event_type = outbox_event_type or event_type
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": ob_event_type,
                        "subject": t_dict["active_correlation_id"]
                        or t_dict["correlation_id"]
                        or trip_id,
                        "datacontenttype": "application/json",
                        "data": event_data,
                    }
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            t_dict["active_correlation_id"] or t_dict["correlation_id"] or trip_id,
                            ob_stream,
                            ob_event_type,
                            json.dumps(ce_payload),
                        ),
                    )
                if version_summary or version_source_kind:
                    await db_create_trip_version(
                        tenant_id=tenant_id,
                        trip_id=t_dict["trip_id"],
                        created_by=target_actor,
                        change_summary=version_summary or f"Transition to {target_new_status}",
                        conn=c,
                        source_kind=version_source_kind or "status_change",
                    )
                return t_dict

        if conn is not None:
            return await _exec_transition(conn)
        else:
            async with get_tenant_conn(tenant_id) as c:
                if c:
                    async with c.transaction():
                        return await _exec_transition(c)
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("status") in source_states
        ):
            prior_status = t.get("status")
            t["status"] = target_new_status
            if target_new_status == "PLANNING" and target_correlation_id:
                t["active_correlation_id"] = target_correlation_id
            elif target_new_status in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED"):
                t["active_correlation_id"] = None
            if target_new_status == "ARCHIVED":
                t["archived_from_status"] = archived_from_status or prior_status
            elif target_new_status in (
                "DRAFT",
                "PLANNING",
                "PARTIAL",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
            ):
                t["archived_from_status"] = None
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = target_actor
            t["updated_at"] = datetime.now(UTC).isoformat()
            return cast(dict[str, Any], t)
    raise TripStateConflictError(
        f"Trip '{trip_id}' state changed or transition precondition failed "
        f"(expected state in {source_states}, target '{target_new_status}')"
    )


async def db_start_trip_planning(
    tenant_id: str,
    user_id: str,
    trip_id: str,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
    mode: str = "full",
    user_query: str | None = None,
    metadata: dict[str, Any] | None = None,
    target_day: int | None = None,
    target_section: str | None = None,
    preserve_user_edits: bool = True,
    requested_domains: list[str] | None = None,
    cache_control_no_cache: bool = False,
) -> dict[str, Any]:
    """Transitions trip to PLANNING and inserts outbox + trip_events + workflow_attempts
    atomically in a single PostgreSQL transaction before any planning event is emitted (Gap A).
    Checks idempotency gate on (tenant_id, idempotency_key) to guarantee deduplication.
    """
    idem_key = idempotency_key or f"idem_{uuid.uuid4().hex[:12]}"
    cid = correlation_id or f"cid_{uuid.uuid4().hex[:12]}"
    att_id = f"att_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # Serialize requests sharing a tenant-scoped idempotency key.
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));",
                        (f"{tenant_id}:{idem_key}",),
                    )
                    # 1. Idempotency Gate (Finding F-03 & F-11)
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    # 2. Lock trip row and retrieve metadata
                    await cur.execute(
                        """
                        SELECT trip_id, correlation_id, user_query, user_id, planning_attempt_count, lock_version,
                               destination, departure_city, start_date, end_date
                        FROM trips
                        WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise TripStateConflictError(
                            f"Cannot plan trip '{trip_id}': trip not found, soft-deleted, or not in plan-eligible status"
                        )
                    # Recheck idempotency after acquiring the trip row lock. A concurrent
                    # request may have committed the same key while this request waited.
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    real_trip_id = t_row[0]
                    existing_query = t_row[2]
                    attempt_count = (t_row[4] or 0) + 1
                    lock_ver = (t_row[5] or 0) + 1
                    effective_query = user_query or existing_query or ""
                    from services.common.db_repositories.ai_telemetry import (
                        db_get_ai_budget_remaining,
                    )
                    from services.core.config import get_settings

                    llm_policy = get_settings().llm
                    remaining_budget = await db_get_ai_budget_remaining(
                        tenant_id,
                        user_id,
                        att_id,
                        llm_policy.workflow_cost_budget_usd,
                        llm_policy.tenant_cost_budget_usd,
                        llm_policy.user_cost_budget_usd,
                    )
                    destination = t_row[6]
                    departure_city = t_row[7]
                    s_date = str(t_row[8]) if t_row[8] else None
                    e_date = str(t_row[9]) if t_row[9] else None
                    dates_str = f"{s_date} to {e_date}" if s_date and e_date else None
                    flag_manager = get_feature_flag_manager()
                    enabled_agents: set[str] = set()
                    environment_disabled_agents = set(get_settings().feature_flags.disabled_agents)
                    for capability in DEFAULT_AGENT_REGISTRY.all():
                        tenant_enabled = await flag_manager.is_enabled(
                            f"enable_agent_{capability.agent_id}",
                            tenant_id=tenant_id,
                            default=True,
                        )
                        if (
                            capability.enabled
                            and capability.agent_id not in environment_disabled_agents
                            and tenant_enabled
                        ):
                            enabled_agents.add(capability.agent_id)
                    with tracer.start_as_current_span("ai.plan.execution") as plan_span:
                        plan_span.set_attribute("ai.tenant_id", tenant_id)
                        plan_span.set_attribute("ai.trip_id", str(real_trip_id))
                        plan_span.set_attribute("ai.correlation_id", cid)
                        plan_span.set_attribute("ai.attempt_id", att_id)
                        execution_plan = AgentPlanner().plan(
                            {
                                "origin": departure_city,
                                "destination": destination,
                                "dates": dates_str,
                                "query": effective_query,
                            },
                            set(requested_domains or ["flight", "hotel", "weather", "synthesis"]),
                            tenant_allowed_agents=enabled_agents,
                            available_cost_budget=min(remaining_budget.values()),
                        )
                        selected_domains = sorted(
                            {
                                domain
                                for agent in execution_plan.selected_agents
                                for domain in AgentPlanner().registry.get(agent).domains
                            }
                        )
                        plan_span.set_attribute(
                            "ai.agent.selected_count", len(execution_plan.selected_agents)
                        )
                        plan_span.set_attribute("ai.domain.selected_count", len(selected_domains))
                        carrier: dict[str, str] = {}
                        if TraceContextTextMapPropagator is not None:
                            TraceContextTextMapPropagator().inject(carrier)
                    # 3. Build PlanningInitiatedPayload dictionary
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "correlation_id": cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "user_query": effective_query,
                        "attempt_id": att_id,
                        "planning_attempt_count": attempt_count,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "dates": dates_str,
                        "workflow_mode": mode,
                        "target_day": target_day,
                        "target_section": target_section,
                        "requested_domains": selected_domains,
                        "agent_execution_plan": {
                            "plan_version": execution_plan.plan_version,
                            "registry_version": execution_plan.registry_version,
                            "selected_agents": execution_plan.selected_agents,
                            "skipped_agents": execution_plan.skipped_agents,
                            "execution_order": execution_plan.execution_order,
                            "budgets": execution_plan.budgets,
                        },
                        "preserve_user_edits": preserve_user_edits,
                        "cache_control_no_cache": cache_control_no_cache,
                        "expected_version_number": lock_ver,
                        "idempotency_key": idem_key,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    if carrier.get("traceparent"):
                        payload_dict["_traceparent"] = carrier["traceparent"]
                    # 4. Transition trip via CAS
                    t_res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=[
                            "DRAFT",
                            "PARTIAL",
                            "COMPLETED",
                            "FAILED",
                            "CANCELLED",
                        ],
                        new_status="PLANNING",
                        actor_user_id=user_id,
                        correlation_id=cid,
                        event_type="com.travelbrain.trip.planning_initiated.v1",
                        event_payload=payload_dict,
                        conn=conn,
                        outbox_stream="stream:travel:planning:initiated",
                        outbox_event_type="com.travelbrain.trip.planning_initiated.v1",
                    )
                    # 5. Insert workflow attempt record
                    await cur.execute(
                        """
                        INSERT INTO trip_workflow_attempts (
                            attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                            workflow_mode, status, requested_domains, attempt_number,
                            domain_states, started_at, deadline_at, created_by, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'RUNNING', %s::jsonb, %s, %s::jsonb, NOW(), NOW() + INTERVAL '300 seconds', %s, NOW(), NOW())
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                        """,
                        (
                            att_id,
                            tenant_id,
                            real_trip_id,
                            cid,
                            idem_key,
                            mode,
                            json.dumps(selected_domains),
                            attempt_count,
                            json.dumps(
                                {"agent_execution_plan": payload_dict["agent_execution_plan"]}
                            ),
                            user_id,
                        ),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "correlation_id": cid,
                        "status": "PLANNING",
                        "attempt_id": att_id,
                        "idempotency_key": idem_key,
                        "planning_attempt_count": attempt_count,
                        "lock_version": t_res.get("lock_version", lock_ver),
                    }
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if att.get("tenant_id") == tenant_id and att.get("idempotency_key") == idem_key:
            return {
                "trip_id": att["trip_id"],
                "correlation_id": att["correlation_id"],
                "status": "PLANNING",
                "attempt_id": att["attempt_id"],
                "idempotency_key": idem_key,
                "planning_attempt_count": att.get("attempt_number", 1),
                "lock_version": 1,
            }
    for t in _in_memory_db["trips"].values():
        if (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id) and t.get(
            "tenant_id"
        ) == tenant_id:
            if t.get("status") not in (
                "DRAFT",
                "PARTIAL",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
            ):
                raise TripStateConflictError(
                    f"Cannot plan trip '{trip_id}': status {t.get('status')} not eligible"
                )
            t["status"] = "PLANNING"
            t["active_correlation_id"] = cid
            t["planning_attempt_count"] = t.get("planning_attempt_count", 0) + 1
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = user_id
            t["updated_at"] = datetime.now(UTC).isoformat()
            att_dict = {
                "attempt_id": att_id,
                "tenant_id": tenant_id,
                "trip_id": t["trip_id"],
                "correlation_id": cid,
                "idempotency_key": idem_key,
                "workflow_mode": mode,
                "status": "RUNNING",
                "attempt_number": t["planning_attempt_count"],
            }
            if "trip_workflow_attempts" not in _in_memory_db:
                _in_memory_db["trip_workflow_attempts"] = []
            _in_memory_db["trip_workflow_attempts"].append(att_dict)
            return {
                "trip_id": t["trip_id"],
                "correlation_id": cid,
                "status": "PLANNING",
                "attempt_id": att_id,
                "idempotency_key": idem_key,
                "planning_attempt_count": t["planning_attempt_count"],
                "lock_version": t["lock_version"],
            }
    raise TripStateConflictError(f"Trip '{trip_id}' not found")


async def db_cancel_trip_planning(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Persists CANCELLED status in PostgreSQL first, updates workflow attempts,
    creates version snapshot, and enqueues outbox cancellation event (Gap F).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, correlation_id, active_correlation_id, status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise TripStateConflictError(
                            f"Trip '{trip_id}' cannot be cancelled in current status"
                        )
                    real_trip_id, orig_cid, active_cid, curr_status = (
                        row[0],
                        row[1],
                        row[2],
                        row[3],
                    )
                    if curr_status not in ("PLANNING", "EDITING", "DRAFT"):
                        raise TripStateConflictError(
                            f"Trip '{trip_id}' cannot be cancelled in status '{curr_status}'"
                        )
                    target_cid = active_cid or orig_cid or real_trip_id
                    cancel_payload = {
                        "trip_id": real_trip_id,
                        "correlation_id": target_cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "reason": reason,
                        "cancelled_at": datetime.now(UTC).isoformat(),
                    }
                    await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=["PLANNING", "EDITING", "DRAFT"],
                        new_status="CANCELLED",
                        actor_user_id=user_id,
                        correlation_id=target_cid,
                        event_type="com.travelbrain.trip.planning_cancelled.v1",
                        event_payload=cancel_payload,
                        conn=conn,
                        outbox_stream="stream:travel:planning:cancelled",
                        outbox_event_type="com.travelbrain.trip.planning_cancelled.v1",
                        version_summary=f"Cancelled trip planning: {reason or 'User requested cancellation'}",
                        version_source_kind="cancellation",
                    )
                    await cur.execute(
                        """
                        UPDATE trip_workflow_attempts
                        SET status = 'CANCELLED',
                            cancelled_at = NOW(),
                            updated_at = NOW()
                        WHERE trip_id = %s AND tenant_id = %s AND status IN ('QUEUED', 'RUNNING');
                        """,
                        (real_trip_id, tenant_id),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "correlation_id": target_cid,
                        "status": "CANCELLED",
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id) and t.get(
            "tenant_id"
        ) == tenant_id:
            if t.get("status") not in ("PLANNING", "EDITING", "DRAFT"):
                raise TripStateConflictError(
                    f"Trip '{trip_id}' cannot be cancelled in status {t.get('status')}"
                )
            t["status"] = "CANCELLED"
            t["last_cancelled_correlation_id"] = t.get("active_correlation_id") or t.get(
                "correlation_id"
            )
            t["active_correlation_id"] = None
            t["cancelled_at"] = datetime.now(UTC).isoformat()
            t["lock_version"] = t.get("lock_version", 0) + 1
            t["updated_by"] = user_id
            t["updated_at"] = datetime.now(UTC).isoformat()
            return {
                "trip_id": t["trip_id"],
                "correlation_id": t.get("correlation_id"),
                "status": "CANCELLED",
            }
    raise TripStateConflictError(f"Trip '{trip_id}' not found")


async def db_get_planning_status(tenant_id: str, trip_id: str) -> dict[str, Any]:
    """
    Returns long-running planning workflow status directly from PostgreSQL (Gap G / Section 3.5 & 6.10).
    Works independently of Redis availability.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        raise KeyError(f"Trip '{trip_id}' not found")
    canonical_trip_id = trip.get("trip_id") or trip_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT attempt_id, correlation_id, workflow_mode, status, requested_domains, domain_states,
                               attempt_number, started_at, deadline_at, last_heartbeat_at, error_code, error_message
                        FROM trip_workflow_attempts
                        WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                        ORDER BY created_at DESC LIMIT 1;
                        """,
                        (canonical_trip_id, canonical_trip_id, tenant_id),
                    )
                    attempt = await cur.fetchone()
                    await cur.execute(
                        "SELECT MAX(version_number) FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    v_row = await cur.fetchone()
                    version_num = v_row[0] if v_row and v_row[0] else 0
                    if not attempt and trip.get("status") in ("PLANNING", "EDITING"):
                        raise RuntimeError(
                            "Trip lifecycle is active but no durable workflow attempt exists"
                        )
                    if attempt:
                        return {
                            "trip_id": canonical_trip_id,
                            "status": trip.get("status", "PLANNING"),
                            "correlation_id": attempt[1],
                            "attempt_number": attempt[6],
                            "started_at": str(attempt[7]) if attempt[7] else None,
                            "deadline_at": str(attempt[8]) if attempt[8] else None,
                            "last_heartbeat_at": str(attempt[9]) if attempt[9] else None,
                            "domains": attempt[5] if isinstance(attempt[5], dict) else {},
                            "cancellation_requested": trip.get("status") == "CANCELLED",
                            "last_error_code": attempt[10],
                            "current_version_number": version_num,
                            "events_url": f"/api/v1/trips/{attempt[1]}/stream",
                        }
    return {
        "trip_id": canonical_trip_id,
        "status": trip.get("status", "DRAFT"),
        "correlation_id": trip.get("correlation_id", canonical_trip_id),
        "attempt_number": 1,
        "domains": {},
        "cancellation_requested": trip.get("status") == "CANCELLED",
        "current_version_number": trip.get("lock_version", 1),
        "events_url": f"/api/v1/trips/{trip.get('correlation_id', canonical_trip_id)}/stream",
    }


async def db_retry_trip_planning(
    tenant_id: str,
    user_id: str,
    trip_id: str,
    domains: list[str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Retries failed or degraded domains by checking attempt budget and starting a new execution correlation (Section 6.3)."""
    settings = get_settings().workflow
    latest_attempt = await db_get_workflow_attempt(tenant_id, trip_id)
    target_domains = [settings.normalize_domain(domain) for domain in (domains or [])]
    if not target_domains and latest_attempt:
        dom_states = latest_attempt.get("domain_states", {})
        req_doms = latest_attempt.get(
            "requested_domains", ["flight", "hotel", "weather", "synthesis"]
        )
        for d in req_doms:
            if d != "synthesis":
                d_st = dom_states.get(d, {})
                if d_st.get("status") != "COMPLETED" and d_st.get(
                    "attempt_count", 0
                ) < settings.max_attempts_for(d):
                    target_domains.append(d)
    if not target_domains:
        target_domains = ["flight", "hotel", "weather", "synthesis"]
    new_cid = f"cid_{uuid.uuid4().hex[:12]}"
    idem_key = idempotency_key or f"retry_{uuid.uuid4().hex[:12]}"
    res = await db_start_trip_planning(
        tenant_id=tenant_id,
        user_id=user_id,
        trip_id=trip_id,
        correlation_id=new_cid,
        idempotency_key=idem_key,
        mode="full",
        user_query=f"Retry domains: {', '.join(target_domains)}",
        requested_domains=target_domains,
    )
    return res


async def db_create_and_start_trip_plan(
    tenant_id: str,
    user_id: str,
    title: str,
    user_query: str = "",
    destination: str | None = None,
    departure_city: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
    currency: str = "USD",
    metadata: dict[str, Any] | None = None,
    mode: str = "full",
    idempotency_key: str | None = None,
    cache_control_no_cache: bool = False,
) -> dict[str, Any]:
    """
    Atomically creates a DRAFT trip row, creates version-1 snapshot,
    transitions status to PLANNING, inserts a workflow attempt record,
    writes trip_events, and writes outbox records—all within a single
    PostgreSQL transaction (Finding F-05).
    Checks idempotency gate on (tenant_id, idempotency_key) to guarantee deduplication.
    """
    idem_key = idempotency_key or f"plan_{uuid.uuid4().hex[:16]}"
    cid = f"cid_{uuid.uuid4().hex[:12]}"
    trip_id = f"trip_{cid}"
    att_id = f"att_{uuid.uuid4().hex[:12]}"
    evt_draft_id = f"evt_{uuid.uuid4().hex[:12]}"
    evt_init_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_json = json.dumps(metadata or {})
    s_date = str(start_date) if start_date else None
    e_date = str(end_date) if end_date else None
    dates_str = f"{s_date} to {e_date}" if s_date and e_date else None
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # Serialize requests sharing a tenant-scoped idempotency key.
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));",
                        (f"{tenant_id}:{idem_key}",),
                    )
                    # 1. Idempotency Gate (Finding F-03 & F-11)
                    await cur.execute(
                        """
                        SELECT a.attempt_id, a.trip_id, a.correlation_id, a.status, a.attempt_number,
                               t.status, t.lock_version
                        FROM trip_workflow_attempts a
                        JOIN trips t ON t.trip_id = a.trip_id AND t.tenant_id = a.tenant_id
                        WHERE a.tenant_id = %s AND a.idempotency_key = %s;
                        """,
                        (tenant_id, idem_key),
                    )
                    existing_attempt = await cur.fetchone()
                    if existing_attempt:
                        return {
                            "trip_id": existing_attempt[1],
                            "correlation_id": existing_attempt[2],
                            "status": existing_attempt[5],
                            "attempt_status": existing_attempt[3],
                            "attempt_id": existing_attempt[0],
                            "idempotency_key": idem_key,
                            "planning_attempt_count": existing_attempt[4],
                            "lock_version": existing_attempt[6],
                        }
                    # 2. User profile
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    # 3. Create trip row directly in PLANNING state
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, planning_attempt_count, planning_started_at, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'PLANNING', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            trip_id,
                            tenant_id,
                            user_id,
                            cid,
                            cid,
                            user_query,
                            title,
                            destination,
                            departure_city,
                            s_date,
                            e_date,
                            currency,
                            meta_json,
                        ),
                    )
                    await cur.fetchone()
                    # 4. Version 1 snapshot
                    await db_create_trip_version(
                        tenant_id,
                        trip_id,
                        user_id,
                        "Initial Draft & Workflow Start",
                        conn=conn,
                        source_kind="initial_draft",
                    )
                    # 5. Workflow attempt
                    await cur.execute(
                        """
                        INSERT INTO trip_workflow_attempts (
                            attempt_id, tenant_id, trip_id, correlation_id, idempotency_key,
                            workflow_mode, status, requested_domains, attempt_number,
                            started_at, deadline_at, created_by, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'RUNNING', %s::jsonb, 1, NOW(), NOW() + INTERVAL '300 seconds', %s, NOW(), NOW())
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                        """,
                        (
                            att_id,
                            tenant_id,
                            trip_id,
                            cid,
                            idem_key,
                            mode,
                            json.dumps(["flight", "hotel", "weather", "synthesis"]),
                            user_id,
                        ),
                    )
                    # 6. Draft created event & outbox
                    draft_payload = {
                        "trip_id": trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": cid,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "status": "PLANNING",
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    ce_draft_payload = {
                        "specversion": "1.0",
                        "id": evt_draft_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": draft_payload,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_draft_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(draft_payload),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            cid,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.created.v1",
                            json.dumps(ce_draft_payload),
                        ),
                    )
                    # 7. Planning initiated event & outbox
                    init_payload = {
                        "trip_id": trip_id,
                        "correlation_id": cid,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "user_query": user_query,
                        "attempt_id": att_id,
                        "planning_attempt_count": 1,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "dates": dates_str,
                        "workflow_mode": mode,
                        "target_day": None,
                        "target_section": None,
                        "requested_domains": [
                            "flight",
                            "hotel",
                            "weather",
                            "synthesis",
                        ],
                        "preserve_user_edits": True,
                        "cache_control_no_cache": cache_control_no_cache,
                        "expected_version_number": 1,
                        "idempotency_key": idem_key,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    ce_init_payload = {
                        "specversion": "1.0",
                        "id": evt_init_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.planning_initiated.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": init_payload,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_init_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.planning_initiated.v1",
                            json.dumps(init_payload),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            cid,
                            "stream:travel:planning:initiated",
                            "com.travelbrain.trip.planning_initiated.v1",
                            json.dumps(ce_init_payload),
                        ),
                    )
                    return {
                        "trip_id": trip_id,
                        "correlation_id": cid,
                        "status": "PLANNING",
                        "attempt_id": att_id,
                        "idempotency_key": idem_key,
                        "planning_attempt_count": 1,
                        "lock_version": 1,
                    }
    # In-memory fallback
    for att in _in_memory_db.get("trip_workflow_attempts", []):
        if att.get("tenant_id") == tenant_id and att.get("idempotency_key") == idem_key:
            return {
                "trip_id": att["trip_id"],
                "correlation_id": att["correlation_id"],
                "status": "PLANNING",
                "attempt_id": att["attempt_id"],
                "idempotency_key": idem_key,
                "planning_attempt_count": att.get("attempt_number", 1),
                "lock_version": 1,
            }
    t_dict = {
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": cid,
        "active_correlation_id": cid,
        "title": title,
        "user_query": user_query,
        "destination": destination,
        "departure_city": departure_city,
        "start_date": s_date,
        "end_date": e_date,
        "currency": currency,
        "metadata": metadata or {},
        "status": "PLANNING",
        "planning_attempt_count": 1,
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][trip_id] = t_dict
    att_dict = {
        "attempt_id": att_id,
        "tenant_id": tenant_id,
        "trip_id": trip_id,
        "correlation_id": cid,
        "idempotency_key": idem_key,
        "workflow_mode": mode,
        "status": "RUNNING",
        "attempt_number": 1,
    }
    if "trip_workflow_attempts" not in _in_memory_db:
        _in_memory_db["trip_workflow_attempts"] = []
    _in_memory_db["trip_workflow_attempts"].append(att_dict)
    return {
        "trip_id": trip_id,
        "correlation_id": cid,
        "status": "PLANNING",
        "attempt_id": att_id,
        "idempotency_key": idem_key,
        "planning_attempt_count": 1,
        "lock_version": 1,
    }
