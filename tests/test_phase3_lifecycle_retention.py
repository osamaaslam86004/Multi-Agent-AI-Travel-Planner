import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("APP_ENVIRONMENT", "development")
os.environ.setdefault("ALLOW_DEV_DB_FALLBACK", "true")
"""
Comprehensive Unit & Integration Test Suite for Phase 3.5 Data Lifecycle & Retention Engineering.
Validates:
- Account deletion grace period scheduling & cancellation recovery flow.
- Outbox and trip events retention purges.
- Trip active status retention and automatic transition to ARCHIVED.
- Hard deletion & profile anonymization / PII scrubbing.
- Transient Redis key TTL audit and enforcement.
- Automated cleanup maintenance CLI integration.
"""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from services.auth_service.models import AccountStatus
from services.auth_service.user_lifecycle import UserLifecycleService
from services.common.db import (
    _in_memory_db,
    db_archive_expired_trips,
    db_purge_expired_outbox,
    db_purge_expired_trip_events,
    db_purge_hard_deleted_accounts,
)
from services.common.pii_redactor import (
    anonymize_user_profile_data,
    redact_pii,
    scrub_trip_pii,
)
from tools.cleanup_expired_data import audit_and_enforce_redis_ttls, run_data_cleanup


async def test_pii_redactor_and_anonymization():
    """Verify PII redaction, profile anonymization, and trip payload scrubbing."""
    raw_text = "User email test.user@domain.com, SSN 123-45-6789, Phone 555-123-4567, Card 4111222233334444"
    cleaned = redact_pii(raw_text)
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_SSN]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_CARD]" in cleaned
    user_dict = {
        "user_id": "usr_pii_999",
        "email": "john.doe@example.com",
        "display_name": "John Doe",
        "avatar_url": "https://example.com/avatar.jpg",
        "bio": "Frequent traveler",
    }
    anon = anonymize_user_profile_data(user_dict)
    assert anon["display_name"] == "[DELETED_USER]"
    assert anon["email"].endswith("@anonymized.local")
    assert anon["avatar_url"] is None
    assert anon["bio"] is None
    assert anon["status"] == "deleted"
    trip_payload = {
        "user_query": "Fly to Tokyo for john.doe@example.com",
        "itinerary": "Flight confirmed for SSN 123-45-6789",
        "final_response": "Call 555-123-4567 for help",
    }
    scrubbed = scrub_trip_pii(trip_payload)
    assert "[REDACTED_EMAIL]" in scrubbed["user_query"]
    assert "[REDACTED_SSN]" in scrubbed["itinerary"]
    assert "[REDACTED_PHONE]" in scrubbed["final_response"]


async def test_schedule_account_deletion_and_cancellation():
    """Verify 30-day soft-deletion grace period scheduling and token cancellation recovery."""
    service = UserLifecycleService()
    profile = await service.get_or_create_profile(
        email="test_deletion@example.com",
        display_name="Deletion Test",
        auth_provider="direct",
    )
    uid = profile.user_id
    # 1. Schedule account deletion
    p_scheduled, cancel_token = await service.schedule_account_deletion(
        uid, grace_period_days=30
    )
    assert p_scheduled.status == AccountStatus.PENDING_DELETION
    assert p_scheduled.deletion_requested_at is not None
    assert p_scheduled.deletion_scheduled_at is not None
    assert cancel_token is not None and len(cancel_token) > 0
    # 2. Cancel account deletion using cancellation token
    p_cancelled = await service.cancel_account_deletion(cancellation_token=cancel_token)
    assert p_cancelled.status == AccountStatus.ACTIVE
    assert p_cancelled.deletion_requested_at is None
    assert p_cancelled.deletion_scheduled_at is None


async def test_database_retention_purges_and_trip_archival():
    """Verify outbox purge, trip_events purge, trip archival, and hard deletion scavenging."""
    now = datetime.now(UTC)
    old_date = (now - timedelta(days=10)).isoformat()
    very_old_date = (now - timedelta(days=100)).isoformat()
    old_trip_date = (now - timedelta(days=800)).isoformat()
    # 1. Outbox test data
    _in_memory_db["outbox"].append(
        {
            "id": "out_1",
            "processed": True,
            "processed_at": old_date,
            "correlation_id": "c1",
        }
    )
    purged_outbox = await db_purge_expired_outbox(days=7)
    assert purged_outbox >= 1
    # 2. Trip events test data
    _in_memory_db["trip_events"].append(
        {
            "id": "evt_1",
            "created_at": very_old_date,
            "correlation_id": "c1",
            "event_type": "test.event",
        }
    )
    purged_events = await db_purge_expired_trip_events(days=90)
    assert purged_events >= 1
    # 3. Trip archival test data
    _in_memory_db["trips"]["trip_old_101"] = {
        "trip_id": "trip_old_101",
        "tenant_id": "default",
        "user_id": "usr_test",
        "correlation_id": "cid_old_101",
        "user_query": "Trip to Paris",
        "status": "DONE",
        "updated_at": old_trip_date,
    }
    archived_count = await db_archive_expired_trips(active_years=2)
    assert archived_count >= 1
    assert _in_memory_db["trips"]["trip_old_101"]["status"] == "ARCHIVED"
    # 4. Hard deletion scavenging past grace period
    past_date = (now - timedelta(days=1)).isoformat()
    _in_memory_db["user_profiles"]["usr_pending_1"] = {
        "user_id": "usr_pending_1",
        "email": "pending1@example.com",
        "display_name": "Pending User 1",
        "status": "pending_deletion",
        "deletion_scheduled_at": past_date,
    }
    scavenged_count = await db_purge_hard_deleted_accounts()
    assert scavenged_count >= 1
    scavenged_p = _in_memory_db["user_profiles"]["usr_pending_1"]
    assert scavenged_p["status"] == "deleted"
    assert scavenged_p["display_name"] == "[DELETED_USER]"
    assert scavenged_p["email"].endswith("@anonymized.local")


async def test_redis_ttl_enforcement_audit():
    """Verify Redis key scan and missing TTL (-1) enforcement logic."""
    mock_redis = AsyncMock()
    mock_redis.scan.side_effect = [
        (0, ["session:s101", "session:s102"]),
        (0, ["barrier:b202"]),
        (0, []),
        (0, []),
        (0, []),
        (0, ["flight:cache:c303"]),
        (0, []),
        (0, []),
    ]
    mock_redis.ttl.return_value = -1
    res = await audit_and_enforce_redis_ttls(mock_redis, dry_run=False)
    assert res["keys_scanned"] > 0
    assert res["keys_updated"] > 0
    assert mock_redis.expire.called


async def test_cleanup_expired_data_cli_run():
    """Verify complete maintenance CLI execution in dry-run and live modes."""
    metrics_dry = await run_data_cleanup(
        outbox_days=7, event_days=90, trip_years=2, dry_run=True
    )
    assert metrics_dry["dry_run"] is True
    assert "timestamp" in metrics_dry
    metrics_live = await run_data_cleanup(
        outbox_days=7, event_days=90, trip_years=2, dry_run=False
    )
    assert metrics_live["dry_run"] is False
    assert "outbox_purged" in metrics_live
    assert "events_purged" in metrics_live
    assert "trips_archived" in metrics_live
    assert "accounts_scavenged" in metrics_live


async def main():
    print("--- Starting Phase 3.5 Retention & Lifecycle Integration Tests ---")
    await test_pii_redactor_and_anonymization()
    print("[PASS] test_pii_redactor_and_anonymization")
    await test_schedule_account_deletion_and_cancellation()
    print("[PASS] test_schedule_account_deletion_and_cancellation")
    await test_database_retention_purges_and_trip_archival()
    print("[PASS] test_database_retention_purges_and_trip_archival")
    await test_redis_ttl_enforcement_audit()
    print("[PASS] test_redis_ttl_enforcement_audit")
    await test_cleanup_expired_data_cli_run()
    print("[PASS] test_cleanup_expired_data_cli_run")
    print("--- All Phase 3.5 Lifecycle Retention Tests Passed Successfully ---")


if __name__ == "__main__":
    asyncio.run(main())
