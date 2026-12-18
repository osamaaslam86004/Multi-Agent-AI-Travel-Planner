"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import logging
from datetime import UTC, datetime, timedelta

from services.common.db_repositories._dispatch import transition_trip
from services.common.db_repositories.connections import (
    _in_memory_db,
    get_admin_conn,
    init_db_pool,
)
from services.shared.exceptions import ServiceUnavailableError, TripStateConflictError

logger = logging.getLogger("travelbrain.db")


async def db_archive_expired_trips(
    active_years: int = 2, dry_run: bool = False, batch_size: int = 1000
) -> int:
    """Archive old completed/partial trips through the lifecycle CAS and audit path."""
    if active_years < 0 or batch_size < 1:
        raise ValueError(
            "Retention years must be non-negative and batch_size must be positive"
        )
    pool = await init_db_pool(service_name="trip_store")
    if pool is not None:
        if dry_run:
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    raise ServiceUnavailableError(
                        "Admin database connection unavailable for retention dry-run"
                    )
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT COUNT(*) FROM trips WHERE status IN ('COMPLETED', 'PARTIAL') AND deleted_at IS NULL AND updated_at < NOW() - (%s * INTERVAL '1 year');",
                        (active_years,),
                    )
                    row = await cur.fetchone()
                    return row[0] if row else 0
        total_archived = 0
        while True:
            batch_archived = 0
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    raise ServiceUnavailableError(
                        "Admin database connection unavailable for retention archive"
                    )
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT trip_id, tenant_id, status, correlation_id
                        FROM trips
                        WHERE status IN ('COMPLETED', 'PARTIAL')
                          AND deleted_at IS NULL
                          AND updated_at < NOW() - (%s * INTERVAL '1 year')
                        ORDER BY updated_at ASC
                        LIMIT %s
                        FOR UPDATE SKIP LOCKED;
                        """,
                        (active_years, batch_size),
                    )
                    candidates = await cur.fetchall()
                    for (
                        real_trip_id,
                        tenant_id,
                        prior_status,
                        correlation_id,
                    ) in candidates:
                        await cur.execute(
                            "SELECT set_tenant_context(%s);", (tenant_id,)
                        )
                        try:
                            await transition_trip(
                                tenant_id=tenant_id,
                                trip_id=real_trip_id,
                                expected_status=[prior_status],
                                new_status="ARCHIVED",
                                actor_user_id="system:retention",
                                correlation_id=correlation_id,
                                event_type="com.travelbrain.trip.archived.v1",
                                event_payload={
                                    "trip_id": real_trip_id,
                                    "tenant_id": tenant_id,
                                    "previous_status": prior_status,
                                    "reason": "retention_policy",
                                },
                                conn=conn,
                                outbox_stream="stream:travel:trip:events",
                                outbox_event_type="com.travelbrain.trip.archived.v1",
                                version_summary="Archived by retention policy",
                                version_source_kind="retention_archive",
                            )
                            batch_archived += 1
                        except TripStateConflictError:
                            # Concurrent user action won the row-level CAS; leave it untouched.
                            continue
            total_archived += batch_archived
            if len(candidates) < batch_size:
                break
        return total_archived
    cutoff = datetime.now(UTC) - timedelta(days=active_years * 365)
    archived_count = 0
    for trip in _in_memory_db["trips"].values():
        if trip.get("status") in ("COMPLETED", "PARTIAL") and not trip.get(
            "deleted_at"
        ):
            upd = trip.get("updated_at") or trip.get("created_at")
            if upd and str(upd) < cutoff.isoformat():
                if not dry_run:
                    trip["archived_from_status"] = trip.get("status")
                    trip["status"] = "ARCHIVED"
                    trip["archived_at"] = datetime.now(UTC).isoformat()
                    trip["lock_version"] = trip.get("lock_version", 0) + 1
                archived_count += 1
    return archived_count
