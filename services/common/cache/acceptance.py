"""Fail-closed 14-day semantic-cache shadow acceptance evaluator."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from services.common.db_repositories.connections import get_admin_conn, init_db_pool

logger = logging.getLogger("travelbrain.cache.acceptance")


async def evaluate_semantic_cache_acceptance(now: datetime | None = None) -> dict[str, Any]:
    """Evaluate the rolling 14-day benchmark; missing adjudication/metrics fail closed."""
    end = now or datetime.now(UTC)
    if end.tzinfo is None:
        raise ValueError("Acceptance evaluation time must be timezone-aware")
    start = end - timedelta(days=14)
    pool = await init_db_pool(service_name="synthesis_service", allow_fallback=True)
    if pool is None:
        return {"passed": False, "reason": "database_unavailable", "pair_count": 0}
    async with get_admin_conn(
        service_name="synthesis_service", statement_timeout_ms=30_000
    ) as conn:
        if conn is None:
            return {"passed": False, "reason": "database_unavailable", "pair_count": 0}
        async with conn.cursor() as cur:
            await cur.execute(
                """SELECT COUNT(*), COUNT(adjudicated_correct),
                          AVG(CASE WHEN adjudicated_correct IS NULL THEN NULL
                                   WHEN adjudicated_correct THEN 1.0 ELSE 0.0 END),
                          MAX(unsupported_claim_delta_pct), MAX(p99_latency_ms),
                          AVG(token_savings_pct),
                          MIN(evaluated_at), MAX(evaluated_at),
                          COUNT(DISTINCT evaluated_at::date)
                   FROM semantic_cache_shadow_telemetry
                   WHERE evaluated_at >= %s AND evaluated_at <= %s""",
                (start, end),
            )
            row = await cur.fetchone()
    if not row:
        return {"passed": False, "reason": "no_telemetry", "pair_count": 0}
    (
        total,
        adjudicated,
        precision,
        unsupported_delta,
        p99_latency,
        cost_saved,
        first,
        last,
        observed_days,
    ) = row
    pair_count = int(total or 0)
    adjudicated_count = int(adjudicated or 0)
    precision_value = float(precision) if precision is not None else None
    failures: list[str] = []
    if pair_count < 1000:
        failures.append("fewer_than_1000_shadow_pairs")
    if adjudicated_count < 1000 or precision_value is None:
        failures.append("fewer_than_1000_human_adjudicated_pairs")
    elif precision_value < 0.995:
        failures.append("semantic_precision_below_99_5_percent")
    if (
        first is None
        or last is None
        or (last - first) < timedelta(days=13)
        or int(observed_days or 0) < 14
    ):
        failures.append("insufficient_14_day_observation_window")
    if unsupported_delta is None or float(unsupported_delta) > 0.0:
        failures.append("unsupported_claim_parity_not_proven")
    if p99_latency is None or float(p99_latency) >= 150.0:
        failures.append("p99_latency_target_not_proven")
    if cost_saved is None or float(cost_saved) < 30.0:
        failures.append("token_cost_savings_below_30_percent_or_unmeasured")
    result = {
        "passed": not failures,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "pair_count": pair_count,
        "adjudicated_pair_count": adjudicated_count,
        "precision": precision_value,
        "unsupported_claim_delta_pct": unsupported_delta,
        "p99_latency_ms": p99_latency,
        "average_token_savings_pct": cost_saved,
        "failures": failures,
    }
    async with get_admin_conn(
        service_name="synthesis_service", statement_timeout_ms=10_000
    ) as conn:
        if conn is not None:
            async with conn.cursor() as cur:
                await cur.execute(
                    """INSERT INTO semantic_cache_acceptance_runs
                       (window_start, window_end, pair_count, adjudicated_pair_count,
                        precision, passed, result_json)
                       VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)""",
                    (
                        start,
                        end,
                        pair_count,
                        adjudicated_count,
                        precision_value,
                        not failures,
                        json.dumps(result, default=str),
                    ),
                )
    return result
