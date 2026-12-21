"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from services.common.db_repositories._dispatch import get_trip_by_id
from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)
from services.shared.exceptions import NotFoundError, TripStateConflictError

logger = logging.getLogger("travelbrain.db")


# Legacy db_create_trip_version integrated into unified definition below
async def db_get_trip_version(
    trip_id: str, version_number: int, tenant_id: str = "default", replica: bool = True
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at "
                        "FROM trip_versions WHERE trip_id = %s AND version_number = %s;",
                        (trip_id, version_number),
                    )
                    r = await cur.fetchone()
                    if r:
                        return {
                            "version_id": r[0],
                            "trip_id": r[1],
                            "tenant_id": r[2],
                            "version_number": r[3],
                            "snapshot_payload": json.loads(r[4])
                            if isinstance(r[4], str)
                            else r[4],
                            "change_summary": r[5],
                            "created_by": r[6],
                            "created_at": str(r[7]) if r[7] else None,
                        }
                    return None
    for v in _in_memory_db["trip_versions"]:
        if v.get("trip_id") == trip_id and v.get("version_number") == version_number:
            return cast(dict[str, Any], v)
    return None


async def db_get_trip_versions(
    tenant_id: str = "default",
    trip_id: str | None = None,
    replica: bool = True,
    limit: int = 50,
    offset: int = 0,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """
    Retrieves all historical version snapshots for a given trip in ascending version order.
    Handles both positional and keyword argument variations (trip_id / tenant_id).
    """
    if not trip_id and "trip_id" in kwargs:
        trip_id = kwargs["trip_id"]
    if not trip_id and tenant_id != "default":
        trip_id = tenant_id
        tenant_id = kwargs.get("tenant_id", "default")
    if not trip_id:
        return []

    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at "
                        "FROM trip_versions WHERE trip_id = %s AND tenant_id = %s "
                        "ORDER BY version_number ASC;",
                        (trip_id, tenant_id),
                    )
                    rows = await cur.fetchall()
                    results = []
                    for r in rows:
                        results.append(
                            {
                                "version_id": r[0],
                                "trip_id": r[1],
                                "tenant_id": r[2],
                                "version_number": r[3],
                                "snapshot_payload": json.loads(r[4])
                                if isinstance(r[4], str)
                                else r[4],
                                "change_summary": r[5],
                                "created_by": r[6],
                                "created_at": str(r[7]) if r[7] else None,
                            }
                        )
                    return results
    results = []
    for v in _in_memory_db["trip_versions"]:
        if v.get("trip_id") == trip_id and v.get("tenant_id", "default") == tenant_id:
            results.append(v)
    results.sort(key=lambda x: x.get("version_number", 0))
    return results


async def db_create_trip_version(
    tenant_id: str,
    trip_id: str,
    created_by: str,
    change_summary: str | None = None,
    conn: Any = None,
    source_kind: str | None = None,
    correlation_id: str | None = None,
    base_version_number: int | None = None,
) -> dict[str, Any] | str:
    """
    Automatically creates an immutable snapshot in trip_versions inside the same
    tenant-scoped transaction as the user-visible mutation.
    """
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("db_create_trip_version requires a non-empty tenant_id")
    if not trip_id or not created_by:
        raise ValueError("db_create_trip_version requires trip_id and created_by")
    tenant_id = tenant_id.strip()
    version_id = f"ver_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:

        async def _exec(c: Any) -> Any:
            async with c.cursor() as cur:
                # 1. Lock trip row and get metadata
                await cur.execute(
                    """
                    SELECT trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                           user_query, status, lock_version, created_at, updated_at,
                           title, destination, departure_city, start_date, end_date, currency, metadata,
                           flight_results, hotel_results, weather_results, itinerary, final_response
                    FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s
                    FOR UPDATE;
                    """,
                    (trip_id, trip_id, tenant_id),
                )
                t_row = await cur.fetchone()
                if not t_row:
                    raise KeyError(f"Trip '{trip_id}' not found for versioning")
                real_trip_id = t_row[0]
                # 2. Fetch itinerary items in deterministic order
                await cur.execute(
                    """
                    SELECT item_id, day_number, sort_order, title, description, category,
                           start_time, end_time, location_name, latitude, longitude,
                           estimated_cost, currency, booking_reference, metadata
                    FROM itinerary_items
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY day_number, sort_order, item_id;
                    """,
                    (real_trip_id, tenant_id),
                )
                items = [
                    {
                        "item_id": r[0],
                        "day_number": r[1],
                        "sort_order": r[2],
                        "title": r[3],
                        "description": r[4],
                        "category": r[5],
                        "start_time": str(r[6]) if r[6] else None,
                        "end_time": str(r[7]) if r[7] else None,
                        "location_name": r[8],
                        "latitude": float(r[9]) if r[9] is not None else None,
                        "longitude": float(r[10]) if r[10] is not None else None,
                        "estimated_cost": float(r[11] or 0.0),
                        "currency": r[12] or "USD",
                        "booking_reference": r[13],
                        "metadata": json.loads(r[14])
                        if isinstance(r[14], str)
                        else (r[14] or {}),
                    }
                    for r in await cur.fetchall()
                ]
                # 3. Fetch budget entries
                await cur.execute(
                    """
                    SELECT entry_id, category, allocated_amount, actual_amount, currency, notes
                    FROM budget_entries
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY category, entry_id;
                    """,
                    (real_trip_id, tenant_id),
                )
                budgets = [
                    {
                        "entry_id": r[0],
                        "category": r[1],
                        "allocated_amount": float(r[2] or 0.0),
                        "actual_amount": float(r[3] or 0.0),
                        "currency": r[4] or "USD",
                        "notes": r[5],
                    }
                    for r in await cur.fetchall()
                ]
                # 4. Fetch provider provenance
                provenance = []
                await cur.execute(
                    """
                    SELECT provenance_id, provider_name, domain, fetch_status,
                           raw_payload_hash, latency_ms, fetched_at, correlation_id,
                           attempt_id, event_id, provider_id, expires_at, source_url,
                           freshness_seconds, metadata
                    FROM provider_provenance
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY fetched_at;
                    """,
                    (real_trip_id, tenant_id),
                )
                provenance = [
                    {
                        "provenance_id": r[0],
                        "provider_name": r[1],
                        "domain": r[2],
                        "fetch_status": r[3],
                        "raw_payload_hash": r[4],
                        "latency_ms": float(r[5] or 0.0),
                        "fetched_at": str(r[6]) if r[6] else None,
                        "correlation_id": r[7],
                        "attempt_id": r[8],
                        "event_id": r[9],
                        "provider_id": r[10],
                        "expires_at": str(r[11]) if r[11] else None,
                        "source_url": r[12],
                        "freshness_seconds": r[13],
                        "metadata": json.loads(r[14])
                        if isinstance(r[14], str)
                        else (r[14] or {}),
                    }
                    for r in await cur.fetchall()
                ]
                # 5. Fetch collaborators
                collaborators = []
                await cur.execute(
                    """
                    SELECT user_id, role, invited_by, created_at
                    FROM trip_collaborators
                    WHERE trip_id = %s AND tenant_id = %s
                    ORDER BY created_at;
                    """,
                    (real_trip_id, tenant_id),
                )
                collaborators = [
                    {
                        "user_id": r[0],
                        "role": r[1],
                        "invited_by": r[2],
                        "created_at": str(r[3]) if r[3] else None,
                    }
                    for r in await cur.fetchall()
                ]
                # 6. Next version number
                await cur.execute(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                    (real_trip_id, tenant_id),
                )
                next_v = (await cur.fetchone())[0]
                # 7. Derive source.kind and correlation_id
                effective_kind = source_kind
                if not effective_kind:
                    if created_by.startswith(("system:trip-store", "system:synthesis")):
                        effective_kind = "ai_generation"
                    elif created_by.startswith("system:workflow"):
                        effective_kind = "workflow_retry"
                    else:
                        effective_kind = "manual_edit"
                eff_cid = correlation_id or t_row[3] or real_trip_id
                eff_base_v = (
                    base_version_number
                    if base_version_number is not None
                    else (next_v - 1)
                )
                meta_val = t_row[16] or {}
                if isinstance(meta_val, str):
                    try:
                        meta_val = json.loads(meta_val)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        meta_val = {}
                # 8. Build canonical JSONB snapshot payload (Section 5.2)
                snapshot = {
                    "schema_version": 1,
                    "trip": {
                        "trip_id": real_trip_id,
                        "tenant_id": t_row[1],
                        "user_id": t_row[2],
                        "status": t_row[6],
                        "user_query": t_row[5] or "",
                        "title": t_row[10] or "",
                        "destination": t_row[11] or "",
                        "departure_city": t_row[12] or "",
                        "start_date": str(t_row[13]) if t_row[13] else None,
                        "end_date": str(t_row[14]) if t_row[14] else None,
                        "currency": t_row[15] or "USD",
                        "metadata": meta_val,
                        "flight_results": t_row[17] or "",
                        "hotel_results": t_row[18] or "",
                        "weather_results": t_row[19] or "",
                        "itinerary": t_row[20] or "",
                        "final_response": t_row[21] or "",
                        "lock_version": t_row[7],
                    },
                    "itinerary_items": items,
                    "budget_entries": budgets,
                    "provider_provenance": provenance,
                    "collaborators": collaborators,
                    "source": {
                        "kind": effective_kind,
                        "correlation_id": eff_cid,
                        "actor_user_id": created_by,
                        "base_version_number": eff_base_v,
                    },
                }
                summary_text = change_summary or f"Trip update ({effective_kind})"
                # 9. Insert into trip_versions
                await cur.execute(
                    """
                    INSERT INTO trip_versions (version_id, trip_id, tenant_id, version_number, snapshot_payload, change_summary, created_by, created_at)
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, NOW())
                    RETURNING version_id, version_number, created_at;
                    """,
                    (
                        version_id,
                        real_trip_id,
                        tenant_id,
                        next_v,
                        json.dumps(snapshot),
                        summary_text,
                        created_by,
                    ),
                )
                v_row = await cur.fetchone()
                # 10. Record trip_events entry in same transaction (Section 5.4)
                event_type_map = {
                    "manual_edit": "trip.manual_edit.v1",
                    "ai_generation": "trip.ai_generation.completed.v1",
                    "ai_targeted_regeneration": "trip.ai_targeted_regeneration.completed.v1",
                    "version_restore": "trip.version.restored.v1",
                    "duplicate": "trip.duplicated.v1",
                    "workflow_retry": "trip.workflow.retry_requested.v1",
                }
                event_type = event_type_map.get(
                    effective_kind, "trip.version.created.v1"
                )
                evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                evt_payload = {
                    "trip_id": real_trip_id,
                    "version_number": next_v,
                    "version_id": version_id,
                    "created_by": created_by,
                    "source_kind": effective_kind,
                    "change_summary": summary_text,
                    "correlation_id": eff_cid,
                }
                await cur.execute(
                    """
                    INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                    VALUES (%s, %s, %s, %s, %s::jsonb);
                    """,
                    (
                        evt_id,
                        tenant_id,
                        eff_cid,
                        event_type,
                        json.dumps(evt_payload),
                    ),
                )
                await cur.execute(
                    "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                    (
                        tenant_id,
                        eff_cid,
                        "stream:travel:trip:events",
                        event_type,
                        json.dumps(
                            {
                                "specversion": "1.0",
                                "id": evt_id,
                                "source": "/services/common/db",
                                "type": event_type,
                                "subject": eff_cid,
                                "datacontenttype": "application/json",
                                "data": evt_payload,
                            }
                        ),
                    ),
                )
                return {
                    "version_id": v_row[0],
                    "trip_id": real_trip_id,
                    "tenant_id": tenant_id,
                    "version_number": v_row[1],
                    "snapshot_payload": snapshot,
                    "change_summary": summary_text,
                    "created_by": created_by,
                    "created_at": str(v_row[2]),
                }

        if conn is not None:
            return str(await _exec(conn))
        else:
            async with get_tenant_conn(tenant_id) as c:
                if c:
                    return str(await _exec(c))
    return {
        "version_id": version_id,
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "version_number": 1,
        "snapshot_payload": {},
        "change_summary": change_summary or "Fallback version",
        "created_by": created_by,
        "created_at": datetime.now(UTC).isoformat(),
    }


async def db_restore_trip_version(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    version_number: int,
    expected_lock_version: int | None = None,
    change_summary: str | None = None,
) -> dict[str, Any]:
    """
    Atomically rolls back a trip to a historical version snapshot by creating a NEW version snapshot for the rollback (Section 5.6).
    Rejects if trip is in PLANNING or EDITING state.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    # 1. Lock trip row
                    await cur.execute(
                        "SELECT trip_id, user_id, status, lock_version FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, _owner_id, current_status, current_lock = (
                        t_row[0],
                        t_row[1],
                        t_row[2],
                        t_row[3],
                    )
                    # 2. Reject if active workflow state (PLANNING or EDITING)
                    if current_status in ("PLANNING", "EDITING"):
                        raise TripStateConflictError(
                            f"Cannot restore trip version while trip is in active state '{current_status}'"
                        )
                    # 3. Check optimistic concurrency lock version if provided
                    if (
                        expected_lock_version is not None
                        and expected_lock_version != current_lock
                    ):
                        raise ValueError(
                            f"Lock version conflict: expected {expected_lock_version}, current is {current_lock}"
                        )
                    # 4. Load immutable target snapshot_payload
                    await cur.execute(
                        "SELECT snapshot_payload FROM trip_versions WHERE trip_id = %s AND tenant_id = %s AND version_number = %s;",
                        (real_trip_id, tenant_id, version_number),
                    )
                    v_row = await cur.fetchone()
                    if not v_row:
                        raise KeyError(
                            f"Version {version_number} not found for trip '{trip_id}'"
                        )
                    snap = (
                        v_row[0] if isinstance(v_row[0], dict) else json.loads(v_row[0])
                    )
                    # 5. Extract snapshot objects and normalize status
                    snap_trip = snap.get("trip", {})
                    snap_items = snap.get("itinerary_items", [])
                    snap_budgets = snap.get("budget_entries", [])
                    snap_prov = snap.get("provider_provenance", [])
                    target_status = snap_trip.get("status", "COMPLETED")
                    if target_status in ("PLANNING", "EDITING"):
                        target_status = "DRAFT"
                    # 6. Restore trip metadata
                    await cur.execute(
                        """
                        UPDATE trips
                        SET title = %s,
                            destination = %s,
                            departure_city = %s,
                            start_date = %s,
                            end_date = %s,
                            currency = %s,
                            user_query = %s,
                            flight_results = %s,
                            hotel_results = %s,
                            weather_results = %s,
                            itinerary = %s,
                            final_response = %s,
                            status = %s,
                            active_correlation_id = NULL,
                            planning_started_at = NULL,
                            planning_completed_at = CASE WHEN %s IN ('COMPLETED', 'PARTIAL') THEN NOW() ELSE NULL END,
                            cancelled_at = CASE WHEN %s = 'CANCELLED' THEN NOW() ELSE NULL END,
                            last_failed_at = CASE WHEN %s = 'FAILED' THEN NOW() ELSE NULL END,
                            archived_at = CASE WHEN %s = 'ARCHIVED' THEN COALESCE(archived_at, NOW()) ELSE NULL END,
                            metadata = %s::jsonb,
                            updated_by = %s,
                            updated_at = NOW(),
                            lock_version = lock_version + 1
                        WHERE trip_id = %s AND tenant_id = %s AND deleted_at IS NULL;
                        """,
                        (
                            snap_trip.get("title"),
                            snap_trip.get("destination"),
                            snap_trip.get("departure_city"),
                            snap_trip.get("start_date"),
                            snap_trip.get("end_date"),
                            snap_trip.get("currency", "USD"),
                            snap_trip.get("user_query", ""),
                            snap_trip.get("flight_results", ""),
                            snap_trip.get("hotel_results", ""),
                            snap_trip.get("weather_results", ""),
                            snap_trip.get("itinerary", ""),
                            snap_trip.get("final_response", ""),
                            target_status,
                            target_status,
                            target_status,
                            target_status,
                            target_status,
                            json.dumps(snap_trip.get("metadata", {})),
                            user_id,
                            real_trip_id,
                            tenant_id,
                        ),
                    )
                    # 7. Reinsert itinerary_items
                    await cur.execute(
                        "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for item in snap_items:
                        item_id = item.get("item_id") or f"item_{uuid.uuid4().hex[:12]}"
                        meta = item.get("metadata") or {}
                        if isinstance(meta, dict) and "edit" not in meta:
                            meta["edit"] = {
                                "is_user_edited": True,
                                "edited_by": user_id,
                                "edited_at": datetime.now(UTC).isoformat(),
                                "edit_source": "version_restore",
                                "locked_from_regeneration": True,
                            }
                        await cur.execute(
                            """
                            INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW(), NOW());
                            """,
                            (
                                item_id,
                                real_trip_id,
                                tenant_id,
                                item.get("day_number", 1),
                                item.get("sort_order", 1),
                                item.get("title", "Untitled"),
                                item.get("description"),
                                item.get("category", "activity"),
                                item.get("start_time"),
                                item.get("end_time"),
                                item.get("location_name"),
                                item.get("latitude"),
                                item.get("longitude"),
                                item.get("estimated_cost", 0.0),
                                item.get("currency", "USD"),
                                item.get("booking_reference"),
                                json.dumps(meta),
                            ),
                        )
                    # 8. Reinsert budget_entries
                    await cur.execute(
                        "DELETE FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for b in snap_budgets:
                        entry_id = b.get("entry_id") or f"bud_{uuid.uuid4().hex[:12]}"
                        await cur.execute(
                            """
                            INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW());
                            """,
                            (
                                entry_id,
                                real_trip_id,
                                tenant_id,
                                b.get("category", "misc"),
                                b.get("allocated_amount", 0.0),
                                b.get("actual_amount", 0.0),
                                b.get("currency", "USD"),
                                b.get("notes"),
                            ),
                        )
                    # 9. Restore the exact provenance snapshot, including an empty snapshot.
                    await cur.execute(
                        "DELETE FROM provider_provenance WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    for prov in snap_prov:
                        provenance_id = (
                            prov.get("provenance_id") or f"prov_{uuid.uuid4().hex[:12]}"
                        )
                        await cur.execute(
                            """
                                INSERT INTO provider_provenance (provenance_id, trip_id, tenant_id, provider_name, domain, fetch_status, latency_ms, raw_payload_hash, fetched_at)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW());
                                """,
                            (
                                provenance_id,
                                real_trip_id,
                                tenant_id,
                                prov.get("provider_name", "unknown"),
                                prov.get("domain", "general"),
                                prov.get("fetch_status", "live"),
                                prov.get("latency_ms", 0.0),
                                prov.get("raw_payload_hash"),
                            ),
                        )
                    # 10. Create NEW version snapshot representing the rollback with source.kind='version_restore'
                    summary_text = (
                        change_summary
                        or f"Restored snapshot from version {version_number}"
                    )
                    new_version = await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        summary_text,
                        conn=conn,
                        source_kind="version_restore",
                        base_version_number=version_number,
                    )
                    restore_event_id = f"evt_{uuid.uuid4().hex[:12]}"
                    restore_payload = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "restored_version": version_number,
                        "source": "version_restore",
                        "actor_user_id": user_id,
                        "status": target_status,
                    }
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.version_restored.v1",
                            json.dumps(
                                {
                                    "specversion": "1.0",
                                    "id": restore_event_id,
                                    "source": "/services/bff-gateway",
                                    "type": "com.travelbrain.trip.version_restored.v1",
                                    "subject": real_trip_id,
                                    "datacontenttype": "application/json",
                                    "data": restore_payload,
                                }
                            ),
                        ),
                    )
                    return {
                        "trip_id": real_trip_id,
                        "restored_version": version_number,
                        "new_version": new_version,
                        "status": target_status,
                    }
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_get_trip_detail(
    trip_id: str, tenant_id: str, replica: bool = False
) -> dict[str, Any]:
    """
    Hydrates full trip details including itinerary_items, budget_entries,
    collaborators, provider_provenance, and current_version_number.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id, replica=replica)
    if not trip:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    canonical_trip_id = trip.get("trip_id") or trip_id
    items = []
    budgets = []
    collaborators = []
    provenance = []
    current_version = 0
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    # 1. Itinerary items
                    await cur.execute(
                        """
                        SELECT item_id, day_number, title, description, category, start_time, end_time,
                               location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, sort_order
                        FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s ORDER BY day_number ASC, sort_order ASC;
                        """,
                        (canonical_trip_id, tenant_id),
                    )
                    i_rows = await cur.fetchall()
                    for r in i_rows:
                        items.append(
                            {
                                "item_id": r[0],
                                "day_number": r[1],
                                "title": r[2],
                                "description": r[3],
                                "category": r[4],
                                "start_time": str(r[5]) if r[5] else None,
                                "end_time": str(r[6]) if r[6] else None,
                                "location_name": r[7],
                                "latitude": r[8],
                                "longitude": r[9],
                                "estimated_cost": float(r[10])
                                if r[10] is not None
                                else 0.0,
                                "currency": r[11] or "USD",
                                "booking_reference": r[12],
                                "metadata": r[13]
                                if isinstance(r[13], dict)
                                else (json.loads(r[13]) if r[13] else {}),
                                "sort_order": r[14],
                            }
                        )
                    # 2. Budget entries
                    await cur.execute(
                        "SELECT entry_id, category, allocated_amount, actual_amount, currency, notes FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    b_rows = await cur.fetchall()
                    for r in b_rows:
                        budgets.append(
                            {
                                "entry_id": r[0],
                                "category": r[1],
                                "allocated_amount": float(r[2])
                                if r[2] is not None
                                else 0.0,
                                "actual_amount": float(r[3])
                                if r[3] is not None
                                else 0.0,
                                "currency": r[4] or "USD",
                                "notes": r[5],
                            }
                        )
                    # 3. Collaborators
                    await cur.execute(
                        "SELECT user_id, role, created_at FROM trip_collaborators WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    c_rows = await cur.fetchall()
                    for r in c_rows:
                        collaborators.append(
                            {
                                "user_id": r[0],
                                "role": r[1],
                                "created_at": str(r[2]) if r[2] else None,
                            }
                        )
                    # 4. Provider provenance
                    await cur.execute(
                        """SELECT provenance_id, provider_name, domain, fetch_status,
                                  latency_ms, fetched_at, correlation_id, attempt_id,
                                  event_id, provider_id, expires_at, source_url,
                                  freshness_seconds, raw_payload_hash, metadata
                           FROM provider_provenance
                           WHERE trip_id = %s AND tenant_id = %s
                           ORDER BY fetched_at DESC;""",
                        (canonical_trip_id, tenant_id),
                    )
                    p_rows = await cur.fetchall()
                    for r in p_rows:
                        provenance.append(
                            {
                                "provenance_id": r[0],
                                "provider_name": r[1],
                                "domain": r[2],
                                "fetch_status": r[3],
                                "latency_ms": r[4],
                                "fetched_at": str(r[5]) if r[5] else None,
                                "correlation_id": r[6],
                                "attempt_id": r[7],
                                "event_id": r[8],
                                "provider_id": r[9],
                                "expires_at": str(r[10]) if r[10] else None,
                                "source_url": r[11],
                                "freshness_seconds": r[12],
                                "raw_payload_hash": r[13],
                                "metadata": json.loads(r[14])
                                if isinstance(r[14], str)
                                else (r[14] or {}),
                            }
                        )
                    # 5. Version number
                    await cur.execute(
                        "SELECT COALESCE(MAX(version_number), 0) FROM trip_versions WHERE trip_id = %s AND tenant_id = %s;",
                        (canonical_trip_id, tenant_id),
                    )
                    v_row = await cur.fetchone()
                    if v_row:
                        current_version = v_row[0] or 0
    detail = {
        **trip,
        "id": trip.get("trip_id") or trip_id,
        "query": trip.get("user_query") or "",
        "itinerary_items": items,
        "budget_entries": budgets,
        "collaborators": collaborators,
        "provider_provenance": provenance,
        "providers_degraded": {
            "flight": trip.get("flight_degraded", False),
            "hotel": trip.get("hotel_degraded", False),
            "weather": trip.get("weather_degraded", False),
        },
        "current_version_number": current_version,
    }
    return detail


async def db_get_version_diff(
    tenant_id: str,
    trip_id: str,
    version_number: int,
    against: str = "current",
    replica: bool = True,
) -> dict[str, Any]:
    """
    Calculates structured diff between a historical version snapshot and current state or another version (Section 5.5).
    """
    versions = await db_get_trip_versions(
        tenant_id=tenant_id, trip_id=trip_id, replica=replica
    )
    target_ver = next(
        (v for v in versions if v.get("version_number") == version_number), None
    )
    if not target_ver:
        raise NotFoundError(f"Version {version_number} not found for trip '{trip_id}'")
    target_snap = target_ver.get("snapshot_payload") or {}
    target_trip = target_snap.get("trip", {})
    target_items = target_snap.get("itinerary_items", [])
    target_budgets = target_snap.get("budget_entries", [])
    target_provenance = target_snap.get("provider_provenance", [])
    if against == "current":
        current_detail = await db_get_trip_detail(
            trip_id, tenant_id=tenant_id, replica=replica
        )
        against_snap = {
            "trip": {
                "title": current_detail.get("title"),
                "destination": current_detail.get("destination"),
                "departure_city": current_detail.get("departure_city"),
                "start_date": str(current_detail.get("start_date"))
                if current_detail.get("start_date")
                else None,
                "end_date": str(current_detail.get("end_date"))
                if current_detail.get("end_date")
                else None,
                "currency": current_detail.get("currency", "USD"),
                "status": current_detail.get("status"),
                "metadata": current_detail.get("metadata", {}),
            },
            "itinerary_items": current_detail.get("itinerary_items", []),
            "budget_entries": current_detail.get("budget_entries", []),
            "provider_provenance": current_detail.get("provider_provenance", []),
        }
        from_version = current_detail.get("current_version_number", 0)
        to_version = version_number
    else:
        try:
            against_num = int(against)
        except ValueError:
            against_num = version_number - 1
        against_ver = next(
            (v for v in versions if v.get("version_number") == against_num), None
        )
        against_snap = (
            (against_ver.get("snapshot_payload") or {}) if against_ver else {}
        )
        from_version = against_num
        to_version = version_number
    against_trip = against_snap.get("trip", {})
    against_items = against_snap.get("itinerary_items", [])
    against_budgets = against_snap.get("budget_entries", [])
    against_provenance = against_snap.get("provider_provenance", [])
    # 1. Metadata diffs
    meta_diff_list = []
    meta_diff_dict = {}
    meta_keys = [
        "title",
        "destination",
        "departure_city",
        "start_date",
        "end_date",
        "currency",
        "status",
        "metadata",
    ]
    for k in meta_keys:
        before_val = against_trip.get(k)
        after_val = target_trip.get(k)
        if before_val != after_val:
            meta_diff_list.append({"path": k, "before": before_val, "after": after_val})
            meta_diff_dict[k] = {"before": before_val, "after": after_val}
    # 2. Itinerary item diffs
    target_item_ids = {
        item.get("item_id"): item
        for item in target_items
        if isinstance(item, dict) and item.get("item_id")
    }
    against_item_ids = {
        item.get("item_id"): item
        for item in against_items
        if isinstance(item, dict) and item.get("item_id")
    }
    added_items = [
        item for iid, item in target_item_ids.items() if iid not in against_item_ids
    ]
    removed_items = [
        item for iid, item in against_item_ids.items() if iid not in target_item_ids
    ]
    modified_items = []
    updated_items = []
    moved_items = []
    reordered_items = []
    for iid, t_item in target_item_ids.items():
        if iid in against_item_ids:
            a_item = against_item_ids[iid]
            if t_item != a_item:
                diff_entry = {"before": a_item, "after": t_item}
                modified_items.append(diff_entry)
                updated_items.append(diff_entry)
                if a_item.get("day_number") != t_item.get("day_number"):
                    moved_items.append(
                        {
                            "item_id": iid,
                            "from_day": a_item.get("day_number"),
                            "to_day": t_item.get("day_number"),
                        }
                    )
                elif a_item.get("sort_order") != t_item.get("sort_order"):
                    reordered_items.append(
                        {
                            "item_id": iid,
                            "day_number": t_item.get("day_number"),
                            "from_sort": a_item.get("sort_order"),
                            "to_sort": t_item.get("sort_order"),
                        }
                    )
    # 3. Budget entry diffs
    target_budget_map = {
        b.get("category"): b
        for b in target_budgets
        if isinstance(b, dict) and b.get("category")
    }
    against_budget_map = {
        b.get("category"): b
        for b in against_budgets
        if isinstance(b, dict) and b.get("category")
    }
    added_budgets = [
        b for cat, b in target_budget_map.items() if cat not in against_budget_map
    ]
    removed_budgets = [
        b for cat, b in against_budget_map.items() if cat not in target_budget_map
    ]
    updated_budgets = []
    for cat, t_b in target_budget_map.items():
        if cat in against_budget_map:
            a_b = against_budget_map[cat]
            if t_b != a_b:
                updated_budgets.append({"before": a_b, "after": t_b})
    target_provenance_map = {
        item.get("provenance_id"): item
        for item in target_provenance
        if isinstance(item, dict) and item.get("provenance_id")
    }
    against_provenance_map = {
        item.get("provenance_id"): item
        for item in against_provenance
        if isinstance(item, dict) and item.get("provenance_id")
    }
    added_provenance = [
        item
        for provenance_id, item in target_provenance_map.items()
        if provenance_id not in against_provenance_map
    ]
    removed_provenance = [
        item
        for provenance_id, item in against_provenance_map.items()
        if provenance_id not in target_provenance_map
    ]
    updated_provenance = [
        {"before": against_provenance_map[provenance_id], "after": item}
        for provenance_id, item in target_provenance_map.items()
        if provenance_id in against_provenance_map
        and item != against_provenance_map[provenance_id]
    ]
    return {
        "trip_id": trip_id,
        "version_number": version_number,
        "against_version": str(against),
        "from_version": from_version,
        "to_version": to_version,
        "changes": {
            "metadata": meta_diff_list,
            "itinerary_items": {
                "added": added_items,
                "removed": removed_items,
                "updated": updated_items,
                "moved": moved_items,
                "reordered": reordered_items,
            },
            "budget_entries": {
                "added": added_budgets,
                "removed": removed_budgets,
                "updated": updated_budgets,
            },
            "provider_provenance": {
                "added": added_provenance,
                "removed": removed_provenance,
                "updated": updated_provenance,
            },
        },
        "added_items": added_items,
        "removed_items": removed_items,
        "modified_items": modified_items,
        "metadata_changes": meta_diff_dict,
    }
