from unittest.mock import AsyncMock, patch

import pytest

from services.common.db_repositories import ai_telemetry
from services.common.llm.cost import estimate_request_cost


def test_cost_estimate_reserves_input_and_output_tokens() -> None:
    result = estimate_request_cost("a" * 400, "gemini", 1000)
    assert result.input_tokens == 100
    assert result.reserved_output_tokens == 1000
    assert result.estimated_usd > 0


@pytest.mark.asyncio
async def test_budget_reservation_is_idempotent_and_enforces_limit() -> None:
    records = ai_telemetry._in_memory_db.setdefault("llm_budget_reservations", [])
    records.clear()
    base = {
        "tenant_id": "tenant_budget_test",
        "user_id": "user",
        "trip_id": "trip",
        "attempt_id": "attempt",
        "agent_id": "agent",
        "idempotency_key": "same-key",
        "reserved_usd": 0.6,
    }
    with patch.object(ai_telemetry, "init_db_pool", AsyncMock(return_value=None)):
        assert await ai_telemetry.db_reserve_ai_budget(base, 1.0)
        assert not await ai_telemetry.db_reserve_ai_budget(base, 1.0)
        await ai_telemetry.db_settle_ai_budget("tenant_budget_test", "same-key", 0.2)
        other = {**base, "idempotency_key": "other-key", "reserved_usd": 0.9}
        assert not await ai_telemetry.db_reserve_ai_budget(other, 1.0)
    assert records[0]["status"] == "SETTLED"


@pytest.mark.asyncio
async def test_cost_report_groups_by_provider_model_agent_and_task() -> None:
    usage = ai_telemetry._in_memory_db["llm_usage"]
    usage.clear()
    usage.append(
        {
            "tenant_id": "report_tenant",
            "provider": "groq",
            "model": "m1",
            "agent_name": "synthesis",
            "task_name": "plan",
            "total_tokens": 20,
            "cost_estimate": 0.01,
            "cache_status": "miss",
        }
    )
    with patch.object(ai_telemetry, "init_db_pool", AsyncMock(return_value=None)):
        report = await ai_telemetry.db_get_ai_cost_report("report_tenant")
    assert report["calls"] == 1 and report["tokens"] == 20
    assert report["groups"][0]["agent"] == "synthesis"
