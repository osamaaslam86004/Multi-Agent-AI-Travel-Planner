"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from typing import Any

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


async def db_reserve_ai_budget(
    reservation: dict[str, Any],
    budget_usd: float,
    *,
    tenant_budget_usd: float | None = None,
    user_budget_usd: float | None = None,
    agent_budget_usd: float | None = None,
) -> bool:
    """Atomically reserve workflow/agent inference budget under tenant RLS."""
    tenant = reservation["tenant_id"]
    key = reservation["idempotency_key"]
    amount = max(0.0, float(reservation["reserved_usd"]))
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (tenant,)
                    )
                    await cur.execute(
                        "SELECT 1 FROM llm_budget_reservations WHERE tenant_id=%s AND idempotency_key=%s",
                        (tenant, key),
                    )
                    if await cur.fetchone():
                        return False  # duplicate reservation: never issue another billed call
                    await cur.execute(
                        "SELECT COALESCE(SUM(COALESCE(settled_usd,reserved_usd)),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE user_id=%s),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE attempt_id=%s),0), COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE agent_id=%s),0) FROM llm_budget_reservations WHERE tenant_id=%s AND created_at >= NOW() - INTERVAL '1 day'",
                        (
                            reservation["user_id"],
                            reservation.get("attempt_id"),
                            reservation["agent_id"],
                            tenant,
                        ),
                    )
                    tenant_sum, user_sum, workflow_sum, agent_sum = map(float, await cur.fetchone())
                    if (
                        workflow_sum + amount > budget_usd
                        or tenant_sum + amount
                        > (tenant_budget_usd if tenant_budget_usd is not None else budget_usd)
                        or user_sum + amount
                        > (user_budget_usd if user_budget_usd is not None else budget_usd)
                        or agent_sum + amount
                        > (agent_budget_usd if agent_budget_usd is not None else budget_usd)
                    ):
                        return False
                    await cur.execute(
                        "INSERT INTO llm_budget_reservations (reservation_id, tenant_id, user_id, trip_id, attempt_id, agent_id, idempotency_key, reserved_usd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            reservation.get("reservation_id") or f"res_{uuid.uuid4().hex[:16]}",
                            tenant,
                            reservation["user_id"],
                            reservation.get("trip_id"),
                            reservation.get("attempt_id"),
                            reservation["agent_id"],
                            key,
                            amount,
                        ),
                    )
                    return True

    def spend(record: dict[str, Any]) -> float:
        return float(
            record["settled_usd"]
            if record.get("settled_usd") is not None
            else record["reserved_usd"]
        )

    current = sum(
        spend(r)
        for r in _in_memory_db.setdefault("llm_budget_reservations", [])
        if r.get("tenant_id") == tenant and r.get("attempt_id") == reservation.get("attempt_id")
    )
    records = _in_memory_db["llm_budget_reservations"]
    if any(r.get("tenant_id") == tenant and r.get("idempotency_key") == key for r in records):
        return False
    tenant_sum = sum(spend(r) for r in records if r.get("tenant_id") == tenant)
    user_sum = sum(
        spend(r)
        for r in records
        if r.get("tenant_id") == tenant and r.get("user_id") == reservation["user_id"]
    )
    agent_sum = sum(
        spend(r)
        for r in records
        if r.get("tenant_id") == tenant and r.get("agent_id") == reservation["agent_id"]
    )
    if (
        current + amount > budget_usd
        or tenant_sum + amount
        > (tenant_budget_usd if tenant_budget_usd is not None else budget_usd)
        or user_sum + amount > (user_budget_usd if user_budget_usd is not None else budget_usd)
        or agent_sum + amount > (agent_budget_usd if agent_budget_usd is not None else budget_usd)
    ):
        return False
    records.append({**reservation, "reserved_usd": amount, "status": "RESERVED"})
    return True


async def db_settle_ai_budget(tenant_id: str, idempotency_key: str, actual_usd: float) -> None:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE llm_budget_reservations SET settled_usd=%s, status='SETTLED', settled_at=NOW() WHERE tenant_id=%s AND idempotency_key=%s",
                        (max(0.0, actual_usd), tenant_id, idempotency_key),
                    )
                return
    for record in _in_memory_db.setdefault("llm_budget_reservations", []):
        if (
            record.get("tenant_id") == tenant_id
            and record.get("idempotency_key") == idempotency_key
        ):
            record.update(settled_usd=max(0.0, actual_usd), status="SETTLED")
            return


async def db_get_ai_budget_remaining(
    tenant_id: str,
    user_id: str,
    attempt_id: str,
    workflow_limit: float,
    tenant_limit: float,
    user_limit: float,
) -> dict[str, float]:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE attempt_id=%s),0),
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)),0),
                        COALESCE(SUM(COALESCE(settled_usd,reserved_usd)) FILTER (WHERE user_id=%s),0)
                        FROM llm_budget_reservations WHERE tenant_id=%s AND created_at >= NOW() - INTERVAL '1 day'""",
                        (attempt_id, user_id, tenant_id),
                    )
                    workflow_used, tenant_used, user_used = map(float, await cur.fetchone())
                    return {
                        "workflow": max(0, workflow_limit - workflow_used),
                        "tenant": max(0, tenant_limit - tenant_used),
                        "user": max(0, user_limit - user_used),
                    }
    records = _in_memory_db.setdefault("llm_budget_reservations", [])
    active = [r for r in records if r.get("tenant_id") == tenant_id]
    workflow_used = sum(
        float(r.get("settled_usd", r.get("reserved_usd", 0)))
        for r in active
        if r.get("attempt_id") == attempt_id
    )
    tenant_used = sum(float(r.get("settled_usd", r.get("reserved_usd", 0))) for r in active)
    user_used = sum(
        float(r.get("settled_usd", r.get("reserved_usd", 0)))
        for r in active
        if r.get("user_id") == user_id
    )
    return {
        "workflow": max(0, workflow_limit - workflow_used),
        "tenant": max(0, tenant_limit - tenant_used),
        "user": max(0, user_limit - user_used),
    }


async def db_get_ai_cost_report(tenant_id: str, *, since_hours: int = 24) -> dict[str, Any]:
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=True) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT provider, model, agent_name, task_name,
                        COUNT(*), COALESCE(SUM(total_tokens),0), COALESCE(SUM(cost_estimate),0),
                        COALESCE(AVG(latency_ms),0), COUNT(*) FILTER (WHERE cache_status='prompt_prefix_hit'),
                        AVG(cache_age_seconds), MAX(cache_ttl_seconds), COUNT(*) FILTER (WHERE cache_status='bypass')
                        FROM llm_usage WHERE tenant_id=%s AND created_at >= NOW()-(%s * INTERVAL '1 hour')
                        GROUP BY provider,model,agent_name,task_name ORDER BY SUM(cost_estimate) DESC""",
                        (tenant_id, max(1, min(8760, since_hours))),
                    )
                    rows = await cur.fetchall()
                    db_groups = [
                        {
                            "provider": r[0],
                            "model": r[1],
                            "agent": r[2],
                            "task": r[3],
                            "calls": r[4],
                            "tokens": r[5],
                            "estimated_cost_usd": float(r[6]),
                            "average_latency_ms": float(r[7]),
                            "cache_hits": r[8],
                            "average_cache_age_seconds": float(r[9]) if r[9] is not None else None,
                            "max_reported_cache_ttl_seconds": r[10],
                            "cache_bypasses": r[11],
                        }
                        for r in rows
                    ]
                    return {
                        "tenant_id": tenant_id,
                        "since_hours": since_hours,
                        "groups": db_groups,
                        "estimated_cost_usd": sum(g["estimated_cost_usd"] for g in db_groups),
                        "actual_billed_cost_usd": None,
                        "calls": sum(g["calls"] for g in db_groups),
                        "tokens": sum(g["tokens"] for g in db_groups),
                    }
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in _in_memory_db.get("llm_usage", []):
        if row.get("tenant_id") != tenant_id:
            continue
        key = (row.get("provider"), row.get("model"), row.get("agent_name"), row.get("task_name"))
        group = groups.setdefault(
            key,
            {
                "provider": key[0],
                "model": key[1],
                "agent": key[2],
                "task": key[3],
                "calls": 0,
                "tokens": 0,
                "estimated_cost_usd": 0.0,
                "cache_hits": 0,
                "cache_bypasses": 0,
                "cache_ages": [],
            },
        )
        group["calls"] += 1
        group["tokens"] += int(row.get("total_tokens", 0))
        group["estimated_cost_usd"] += float(row.get("cost_estimate", 0))
        group["cache_hits"] += int(row.get("cache_status") == "prompt_prefix_hit")
        group["cache_bypasses"] += int(row.get("cache_status") == "bypass")
        if row.get("cache_age_seconds") is not None:
            group["cache_ages"].append(row["cache_age_seconds"])
    for group in groups.values():
        ages = group.pop("cache_ages")
        group["average_cache_age_seconds"] = sum(ages) / len(ages) if ages else None
    items = list(groups.values())
    return {
        "tenant_id": tenant_id,
        "since_hours": since_hours,
        "groups": items,
        "estimated_cost_usd": sum(g["estimated_cost_usd"] for g in items),
        "actual_billed_cost_usd": None,
        "calls": sum(g["calls"] for g in items),
        "tokens": sum(g["tokens"] for g in items),
    }


async def db_get_consolidated_spend_report(
    tenant_id: str,
    *,
    trip_id: str | None = None,
    attempt_id: str | None = None,
    correlation_id: str | None = None,
    since_hours: int = 24,
    replica: bool = True,
) -> dict[str, Any]:
    """Consolidate LLM and external-provider spend into a single reporting surface."""
    from services.common.providers.reporting import (
        ConsolidatedSpendReport,
        DimensionSpendSummary,
        SpendBreakdownItem,
    )

    llm_items: list[dict[str, Any]] = []
    ext_items: list[dict[str, Any]] = []
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT provider, COALESCE(model, 'unknown'),
                                  COALESCE(agent_name, 'synthesis'), COALESCE(task_name, 'trip_plan_synthesis'),
                                  trip_id, attempt_id, correlation_id,
                                  COUNT(*), COALESCE(SUM(total_tokens), 0),
                                  COALESCE(SUM(cost_estimate), 0)
                           FROM llm_usage
                           WHERE tenant_id = %s
                             AND created_at >= NOW() - (%s * INTERVAL '1 hour')
                             AND (%s::varchar IS NULL OR trip_id = %s)
                             AND (%s::varchar IS NULL OR attempt_id = %s)
                             AND (%s::varchar IS NULL OR correlation_id = %s)
                           GROUP BY provider, model, agent_name, task_name, trip_id, attempt_id, correlation_id;""",
                        (
                            tenant_id,
                            max(1, min(8760, since_hours)),
                            trip_id,
                            trip_id,
                            attempt_id,
                            attempt_id,
                            correlation_id,
                            correlation_id,
                        ),
                    )
                    for r in await cur.fetchall():
                        llm_items.append(
                            {
                                "provider": r[0] or "unknown",
                                "model": r[1] or "unknown",
                                "agent": r[2] or "synthesis",
                                "task": r[3] or "trip_plan_synthesis",
                                "trip_id": r[4],
                                "attempt_id": r[5],
                                "correlation_id": r[6],
                                "calls": int(r[7]),
                                "tokens": int(r[8]),
                                "estimated_cost": float(r[9]),
                                "actual_cost": float(r[9]),
                            }
                        )
                    await cur.execute(
                        """SELECT provider_id, COALESCE(provider_name, provider_id),
                                  domain, operation,
                                  trip_id, attempt_id, correlation_id,
                                  currency,
                                  COUNT(*),
                                  COALESCE(SUM(CAST(estimated_cost AS numeric)), 0),
                                  COALESCE(SUM(CAST(actual_cost AS numeric)), 0)
                           FROM provider_usage
                           WHERE tenant_id = %s
                             AND fetched_at >= NOW() - (%s * INTERVAL '1 hour')
                             AND (%s::varchar IS NULL OR trip_id = %s)
                             AND (%s::varchar IS NULL OR attempt_id = %s)
                             AND (%s::varchar IS NULL OR correlation_id = %s)
                           GROUP BY provider_id, provider_name, domain, operation, trip_id, attempt_id, correlation_id, currency;""",
                        (
                            tenant_id,
                            max(1, min(8760, since_hours)),
                            trip_id,
                            trip_id,
                            attempt_id,
                            attempt_id,
                            correlation_id,
                            correlation_id,
                        ),
                    )
                    for r in await cur.fetchall():
                        ext_items.append(
                            {
                                "provider_id": r[0] or "unknown",
                                "provider_name": r[1] or r[0] or "unknown",
                                "domain": r[2] or "unknown",
                                "operation": r[3] or "search",
                                "trip_id": r[4],
                                "attempt_id": r[5],
                                "correlation_id": r[6],
                                "currency": r[7] or "USD",
                                "calls": int(r[8]),
                                "estimated_cost": float(r[9]),
                                "actual_cost": float(r[10]) if r[10] is not None else float(r[9]),
                            }
                        )
    else:
        for row in _in_memory_db.get("llm_usage", []):
            if row.get("tenant_id") != tenant_id:
                continue
            if trip_id and row.get("trip_id") != trip_id:
                continue
            if attempt_id and str(row.get("attempt_id")) != str(attempt_id):
                continue
            if correlation_id and row.get("correlation_id") != correlation_id:
                continue
            llm_items.append(
                {
                    "provider": row.get("provider") or "unknown",
                    "model": row.get("model") or "unknown",
                    "agent": row.get("agent_name") or "synthesis",
                    "task": row.get("task_name") or "trip_plan_synthesis",
                    "trip_id": row.get("trip_id"),
                    "attempt_id": row.get("attempt_id"),
                    "correlation_id": row.get("correlation_id"),
                    "calls": 1,
                    "tokens": int(row.get("total_tokens", 0)),
                    "estimated_cost": float(row.get("cost_estimate", 0.0) or 0.0),
                    "actual_cost": float(row.get("cost_estimate", 0.0) or 0.0),
                }
            )
        for row in _in_memory_db.get("provider_usage", []):
            if row.get("tenant_id") != tenant_id:
                continue
            if trip_id and row.get("trip_id") != trip_id:
                continue
            if attempt_id and str(row.get("attempt_id")) != str(attempt_id):
                continue
            if correlation_id and row.get("correlation_id") != correlation_id:
                continue
            est = float(row.get("estimated_cost", 0.0) or 0.0)
            act = float(row.get("actual_cost", 0.0) or est)
            ext_items.append(
                {
                    "provider_id": row.get("provider_id") or "unknown",
                    "provider_name": row.get("provider_name")
                    or row.get("provider_id")
                    or "unknown",
                    "domain": row.get("domain") or "unknown",
                    "operation": row.get("operation") or "search",
                    "trip_id": row.get("trip_id"),
                    "attempt_id": row.get("attempt_id"),
                    "correlation_id": row.get("correlation_id"),
                    "currency": row.get("currency") or "USD",
                    "calls": 1,
                    "estimated_cost": est,
                    "actual_cost": act,
                }
            )
    details: list[SpendBreakdownItem] = []
    workflow_summary: dict[str, dict[str, Any]] = {}
    agent_summary: dict[str, dict[str, Any]] = {}
    task_summary: dict[str, dict[str, Any]] = {}
    provider_summary: dict[str, dict[str, Any]] = {}
    total_llm_calls = 0
    total_tokens = 0
    llm_estimated_cost = 0.0
    llm_actual_cost = 0.0
    for item in llm_items:
        c = item["calls"]
        t = item["tokens"]
        est = item["estimated_cost"]
        act = item["actual_cost"]
        total_llm_calls += c
        total_tokens += t
        llm_estimated_cost += est
        llm_actual_cost += act
        details.append(
            SpendBreakdownItem(
                category="llm",
                provider_id=item["provider"],
                provider_name=item["provider"],
                agent_or_domain=item["agent"],
                task_or_operation=item["task"],
                trip_id=item["trip_id"],
                attempt_id=str(item["attempt_id"]) if item["attempt_id"] is not None else None,
                correlation_id=item["correlation_id"],
                calls=c,
                tokens=t,
                estimated_cost_usd=round(est, 6),
                actual_billed_cost_usd=round(act, 6),
                currency="USD",
                has_actual_billed_amount=True,
            )
        )
        wf_key = f"{item['trip_id'] or 'unknown'}:{item['attempt_id'] or '1'}"
        wf = workflow_summary.setdefault(
            wf_key,
            {
                "key": wf_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        wf["calls"] += c
        wf["tokens"] += t
        wf["llm_est"] += est
        wf["llm_act"] += act
        ag_key = item["agent"]
        ag = agent_summary.setdefault(
            ag_key,
            {
                "key": ag_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        ag["calls"] += c
        ag["tokens"] += t
        ag["llm_est"] += est
        ag["llm_act"] += act
        tk_key = item["task"]
        tk = task_summary.setdefault(
            tk_key,
            {
                "key": tk_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        tk["calls"] += c
        tk["tokens"] += t
        tk["llm_est"] += est
        tk["llm_act"] += act
        pr_key = item["provider"]
        pr = provider_summary.setdefault(
            pr_key,
            {
                "key": pr_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        pr["calls"] += c
        pr["tokens"] += t
        pr["llm_est"] += est
        pr["llm_act"] += act
    total_ext_calls = 0
    ext_estimated_cost = 0.0
    ext_actual_cost = 0.0
    for item in ext_items:
        c = item["calls"]
        est = item["estimated_cost"]
        act = item["actual_cost"]
        total_ext_calls += c
        ext_estimated_cost += est
        ext_actual_cost += act
        details.append(
            SpendBreakdownItem(
                category="external_provider",
                provider_id=item["provider_id"],
                provider_name=item["provider_name"],
                agent_or_domain=item["domain"],
                task_or_operation=item["operation"],
                trip_id=item["trip_id"],
                attempt_id=str(item["attempt_id"]) if item["attempt_id"] is not None else None,
                correlation_id=item["correlation_id"],
                calls=c,
                tokens=0,
                estimated_cost_usd=round(est, 6),
                actual_billed_cost_usd=round(act, 6),
                currency=item["currency"],
                has_actual_billed_amount=True,
            )
        )
        wf_key = f"{item['trip_id'] or 'unknown'}:{item['attempt_id'] or '1'}"
        wf = workflow_summary.setdefault(
            wf_key,
            {
                "key": wf_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        wf["calls"] += c
        wf["ext_est"] += est
        wf["ext_act"] += act
        ag_key = item["domain"]
        ag = agent_summary.setdefault(
            ag_key,
            {
                "key": ag_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        ag["calls"] += c
        ag["ext_est"] += est
        ag["ext_act"] += act
        tk_key = item["operation"]
        tk = task_summary.setdefault(
            tk_key,
            {
                "key": tk_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        tk["calls"] += c
        tk["ext_est"] += est
        tk["ext_act"] += act
        pr_key = item["provider_id"]
        pr = provider_summary.setdefault(
            pr_key,
            {
                "key": pr_key,
                "calls": 0,
                "tokens": 0,
                "llm_est": 0.0,
                "llm_act": 0.0,
                "ext_est": 0.0,
                "ext_act": 0.0,
            },
        )
        pr["calls"] += c
        pr["ext_est"] += est
        pr["ext_act"] += act

    def make_dim_summaries(
        dim_name: str, src: dict[str, dict[str, Any]]
    ) -> list[DimensionSpendSummary]:
        res = []
        for v in src.values():
            tot_est = v["llm_est"] + v["ext_est"]
            tot_act = v["llm_act"] + v["ext_act"]
            res.append(
                DimensionSpendSummary(
                    dimension_name=dim_name,
                    key=v["key"],
                    calls=v["calls"],
                    tokens=v["tokens"],
                    llm_estimated_cost_usd=round(v["llm_est"], 6),
                    llm_actual_cost_usd=round(v["llm_act"], 6),
                    external_estimated_cost_usd=round(v["ext_est"], 6),
                    external_actual_cost_usd=round(v["ext_act"], 6),
                    total_estimated_cost_usd=round(tot_est, 6),
                    total_actual_cost_usd=round(tot_act, 6),
                )
            )
        return sorted(res, key=lambda x: x.total_actual_cost_usd, reverse=True)

    report = ConsolidatedSpendReport(
        tenant_id=tenant_id,
        since_hours=since_hours,
        trip_id=trip_id,
        attempt_id=attempt_id,
        correlation_id=correlation_id,
        total_calls=total_llm_calls + total_ext_calls,
        total_llm_calls=total_llm_calls,
        total_external_calls=total_ext_calls,
        total_tokens=total_tokens,
        total_estimated_cost_usd=round(llm_estimated_cost + ext_estimated_cost, 6),
        total_actual_billed_cost_usd=round(llm_actual_cost + ext_actual_cost, 6),
        llm_estimated_cost_usd=round(llm_estimated_cost, 6),
        llm_actual_cost_usd=round(llm_actual_cost, 6),
        external_estimated_cost_usd=round(ext_estimated_cost, 6),
        external_actual_cost_usd=round(ext_actual_cost, 6),
        workflow_breakdown=make_dim_summaries("workflow", workflow_summary),
        agent_breakdown=make_dim_summaries("agent", agent_summary),
        task_breakdown=make_dim_summaries("task", task_summary),
        provider_breakdown=make_dim_summaries("provider", provider_summary),
        details=details,
    )
    return report.model_dump(mode="json")


db_get_consolidated_cost_report = db_get_consolidated_spend_report


async def db_record_ai_generation(generation: dict[str, Any]) -> str:
    """Persist one AI generation execution with workflow and task attribution."""
    tenant_id = generation["tenant_id"]
    generation.pop("structured_output", None)
    generation_id = generation.get("generation_id") or f"gen_{uuid.uuid4().hex[:16]}"
    idempotency_key = generation["idempotency_key"]
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, service_name="synthesis_service") as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_generation_records (
                            generation_id, tenant_id, trip_id, correlation_id, attempt_id, event_id, user_id, agent_id, task_type, agent_name, task_name, provider, model, prompt_id, prompt_version, output_schema_version, validation_status, fallback_used, fallback_decisions, traceparent, status, input_hash, output_hash, prompt_tokens, completion_tokens, total_tokens, latency_ms, cost_estimate, error_code, idempotency_key, started_at, completed_at)
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()), %s::timestamptz)
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE SET
                            status = EXCLUDED.status,
                            output_hash = COALESCE(EXCLUDED.output_hash, ai_generation_records.output_hash),
                            prompt_tokens = EXCLUDED.prompt_tokens,
                            completion_tokens = EXCLUDED.completion_tokens,
                            total_tokens = EXCLUDED.total_tokens,
                            latency_ms = COALESCE(EXCLUDED.latency_ms, ai_generation_records.latency_ms),
                            cost_estimate = COALESCE(EXCLUDED.cost_estimate, ai_generation_records.cost_estimate),
                            completed_at = COALESCE(EXCLUDED.completed_at, ai_generation_records.completed_at)
                        RETURNING generation_id;""",
                        (
                            generation_id,
                            tenant_id,
                            generation.get("trip_id"),
                            generation["correlation_id"],
                            generation.get("attempt_id"),
                            generation.get("event_id"),
                            generation.get("user_id"),
                            generation.get("agent_id"),
                            generation.get("task_type"),
                            generation.get("agent_name", "unknown"),
                            generation.get("task_name", "unknown"),
                            generation.get("provider"),
                            generation.get("model"),
                            generation.get("prompt_id"),
                            generation.get("prompt_version"),
                            generation.get("output_schema_version"),
                            generation.get("validation_status"),
                            bool(generation.get("fallback_used", False)),
                            json.dumps(generation.get("fallback_decisions", [])),
                            generation.get("traceparent"),
                            generation.get("status", "COMPLETED"),
                            generation.get("input_hash"),
                            generation.get("output_hash"),
                            int(generation.get("prompt_tokens", 0)),
                            int(generation.get("completion_tokens", 0)),
                            int(generation.get("total_tokens", 0)),
                            generation.get("latency_ms"),
                            generation.get("cost_estimate"),
                            generation.get("error_code"),
                            idempotency_key,
                            generation.get("started_at"),
                            generation.get("completed_at"),
                        ),
                    )
                    row = await cur.fetchone()
                    return str(row[0])
    for existing in _in_memory_db["ai_generation_records"]:
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("idempotency_key") == idempotency_key
        ):
            existing.update({k: v for k, v in generation.items() if v is not None})
            return str(existing["generation_id"])
    generation["generation_id"] = generation_id
    _in_memory_db["ai_generation_records"].append(generation)
    return generation_id


async def db_record_shadow_routing_comparison(comparison: dict[str, Any]) -> str:
    """Persist a shadow model routing policy comparison record idempotently."""
    tenant_id = comparison["tenant_id"]
    comparison_id = comparison.get("comparison_id") or f"srcmp_{uuid.uuid4().hex[:14]}"
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_shadow_routing_audit (
                            comparison_id, tenant_id, task_type, primary_provider, primary_model,
                            shadow_provider, shadow_model, matched, provider_mismatch, model_mismatch,
                            cost_delta_usd, quality_rank_delta, reason_code, primary_candidates,
                            shadow_candidates, correlation_id, attempt_id, evaluated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, COALESCE(%s::timestamptz, NOW())
                        ) ON CONFLICT (comparison_id) DO NOTHING;""",
                        (
                            comparison_id,
                            tenant_id,
                            comparison.get("task_type", "unknown"),
                            comparison.get("primary_provider", "unknown"),
                            comparison.get("primary_model", "unknown"),
                            comparison.get("shadow_provider", "unknown"),
                            comparison.get("shadow_model", "unknown"),
                            bool(comparison.get("matched", True)),
                            bool(comparison.get("provider_mismatch", False)),
                            bool(comparison.get("model_mismatch", False)),
                            float(comparison.get("cost_delta_usd", 0.0)),
                            int(comparison.get("quality_rank_delta", 0)),
                            comparison.get("reason_code", "MATCH"),
                            json.dumps(comparison.get("primary_candidates", [])),
                            json.dumps(comparison.get("shadow_candidates", [])),
                            comparison.get("correlation_id"),
                            comparison.get("attempt_id"),
                            comparison.get("evaluated_at"),
                        ),
                    )
                return comparison_id
    for existing in _in_memory_db.setdefault("ai_shadow_routing_audit", []):
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("comparison_id") == comparison_id
        ):
            return comparison_id
    comparison["comparison_id"] = comparison_id
    _in_memory_db["ai_shadow_routing_audit"].append(comparison)
    return comparison_id


async def db_record_shadow_claim_comparison(comparison: dict[str, Any]) -> str:
    """Persist a shadow claim validation policy comparison record idempotently."""
    tenant_id = comparison["tenant_id"]
    comparison_id = comparison.get("comparison_id") or f"sclmp_{uuid.uuid4().hex[:14]}"
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """INSERT INTO ai_shadow_claim_audit (
                            comparison_id, tenant_id, claim_id, domain, primary_status,
                            primary_confidence, shadow_status, shadow_confidence, matched,
                            status_mismatch, confidence_delta, reason_code, claim_text_hash,
                            evidence_count, evaluated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW())
                        ) ON CONFLICT (comparison_id) DO NOTHING;""",
                        (
                            comparison_id,
                            tenant_id,
                            comparison.get("claim_id", "unknown"),
                            comparison.get("domain", "unknown"),
                            comparison.get("primary_status", "AI_INFERENCE"),
                            float(comparison.get("primary_confidence", 0.0)),
                            comparison.get("shadow_status", "AI_INFERENCE"),
                            float(comparison.get("shadow_confidence", 0.0)),
                            bool(comparison.get("matched", True)),
                            bool(comparison.get("status_mismatch", False)),
                            float(comparison.get("confidence_delta", 0.0)),
                            comparison.get("reason_code", "MATCH"),
                            comparison.get("claim_text_hash", ""),
                            int(comparison.get("evidence_count", 0)),
                            comparison.get("evaluated_at"),
                        ),
                    )
                return comparison_id
    for existing in _in_memory_db.setdefault("ai_shadow_claim_audit", []):
        if (
            existing.get("tenant_id") == tenant_id
            and existing.get("comparison_id") == comparison_id
        ):
            return comparison_id
    comparison["comparison_id"] = comparison_id
    _in_memory_db["ai_shadow_claim_audit"].append(comparison)
    return comparison_id


async def db_get_shadow_comparison_report(
    tenant_id: str, *, since_hours: int = 24
) -> dict[str, Any]:
    """Report aggregated telemetry comparing primary vs shadow candidate policies for routing and claim validation."""
    routing_evals: list[dict[str, Any]] = []
    claim_evals: list[dict[str, Any]] = []
    try:
        pool = await init_db_pool(allow_fallback=True)
    except Exception:  # noqa: BLE001
        pool = None
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=True) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """SELECT task_type, primary_provider, shadow_provider, matched, provider_mismatch, cost_delta_usd, reason_code
                           FROM ai_shadow_routing_audit
                           WHERE tenant_id = %s AND evaluated_at >= NOW() - (%s * INTERVAL '1 hour');""",
                        (tenant_id, max(1, min(8760, since_hours))),
                    )
                    for r in await cur.fetchall():
                        routing_evals.append(
                            {
                                "task_type": r[0],
                                "primary_provider": r[1],
                                "shadow_provider": r[2],
                                "matched": bool(r[3]),
                                "provider_mismatch": bool(r[4]),
                                "cost_delta_usd": float(r[5]),
                                "reason_code": r[6],
                            }
                        )
                    await cur.execute(
                        """SELECT claim_id, domain, primary_status, shadow_status, matched, status_mismatch, confidence_delta, reason_code
                           FROM ai_shadow_claim_audit
                           WHERE tenant_id = %s AND evaluated_at >= NOW() - (%s * INTERVAL '1 hour');""",
                        (tenant_id, max(1, min(8760, since_hours))),
                    )
                    for r in await cur.fetchall():
                        claim_evals.append(
                            {
                                "claim_id": r[0],
                                "domain": r[1],
                                "primary_status": r[2],
                                "shadow_status": r[3],
                                "matched": bool(r[4]),
                                "status_mismatch": bool(r[5]),
                                "confidence_delta": float(r[6]),
                                "reason_code": r[7],
                            }
                        )
    else:
        for r in _in_memory_db.get("ai_shadow_routing_audit", []):
            if r.get("tenant_id") == tenant_id:
                routing_evals.append(r)
        for r in _in_memory_db.get("ai_shadow_claim_audit", []):
            if r.get("tenant_id") == tenant_id:
                claim_evals.append(r)
    tot_routing = len(routing_evals)
    matched_routing = sum(1 for r in routing_evals if r.get("matched"))
    routing_provider_mismatches = sum(1 for r in routing_evals if r.get("provider_mismatch"))
    total_cost_delta = sum(float(r.get("cost_delta_usd", 0.0)) for r in routing_evals)
    routing_reasons: dict[str, int] = {}
    for r in routing_evals:
        rc = r.get("reason_code", "UNKNOWN")
        routing_reasons[rc] = routing_reasons.get(rc, 0) + 1
    routing_summary = {
        "total_evaluations": tot_routing,
        "match_count": matched_routing,
        "mismatch_count": tot_routing - matched_routing,
        "match_rate": round(matched_routing / tot_routing, 4) if tot_routing > 0 else 1.0,
        "provider_mismatch_count": routing_provider_mismatches,
        "total_cost_delta_usd": round(total_cost_delta, 6),
        "reason_breakdown": routing_reasons,
    }
    tot_claim = len(claim_evals)
    matched_claim = sum(1 for c in claim_evals if c.get("matched"))
    status_mismatches = sum(1 for c in claim_evals if c.get("status_mismatch"))
    avg_conf_delta = (
        sum(float(c.get("confidence_delta", 0.0)) for c in claim_evals) / tot_claim
        if tot_claim > 0
        else 0.0
    )
    claim_reasons: dict[str, int] = {}
    status_transitions: dict[str, int] = {}
    for c in claim_evals:
        rc = c.get("reason_code", "UNKNOWN")
        claim_reasons[rc] = claim_reasons.get(rc, 0) + 1
        trans = f"{c.get('primary_status')} -> {c.get('shadow_status')}"
        status_transitions[trans] = status_transitions.get(trans, 0) + 1
    claim_summary = {
        "total_evaluations": tot_claim,
        "match_count": matched_claim,
        "mismatch_count": tot_claim - matched_claim,
        "match_rate": round(matched_claim / tot_claim, 4) if tot_claim > 0 else 1.0,
        "status_mismatch_count": status_mismatches,
        "average_confidence_delta": round(avg_conf_delta, 4),
        "reason_breakdown": claim_reasons,
        "status_transitions": status_transitions,
    }
    return {
        "tenant_id": tenant_id,
        "since_hours": since_hours,
        "routing_comparison": routing_summary,
        "claim_validation_comparison": claim_summary,
    }
