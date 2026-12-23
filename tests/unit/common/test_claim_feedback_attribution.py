from unittest.mock import AsyncMock, patch

import pytest

from services.common.db_repositories import user_content


@pytest.mark.asyncio
async def test_feedback_keeps_claim_and_trip_version_attribution_in_memory() -> None:
    user_content._in_memory_db["user_feedback"].clear()
    feedback = {
        "tenant_id": "tenant_a",
        "user_id": "user_a",
        "trip_id": "trip_a",
        "trip_version_id": "version_4",
        "recommendation_id": "claim-12",
        "feedback_category": "accuracy",
        "rating": 2,
    }
    with patch.object(user_content, "init_db_pool", AsyncMock(return_value=None)):
        feedback_id = await user_content.db_create_user_feedback(feedback)
    assert feedback_id == feedback["feedback_id"]
    assert user_content._in_memory_db["user_feedback"][-1]["recommendation_id"] == "claim-12"
    assert user_content._in_memory_db["user_feedback"][-1]["trip_version_id"] == "version_4"
