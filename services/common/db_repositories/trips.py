"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from services.common.db_repositories._dispatch import (
    db_create_trip_version,
    transition_trip,
)
from services.common.db_repositories.connections import (
    _in_memory_db,
    get_tenant_conn,
    init_db_pool,
)
from services.shared.exceptions import (
    AuthorizationError,
    NotFoundError,
    TripStateConflictError,
)

logger = logging.getLogger("travelbrain.db")


async def upsert_trip_result(
    tenant_id: str,
    user_id: str,
    correlation_id: str,
    user_query: str,
    flight_results: str = "",
    hotel_results: str = "",
    weather_results: str = "",
    destination_results: str = "",
    activities_results: str = "",
    transport_results: str = "",
    requirements_results: str = "",
    itinerary: str = "",
    final_response: str = "",
    flight_degraded: bool = False,
    hotel_degraded: bool = False,
    weather_degraded: bool = False,
    destination_degraded: bool = False,
    activities_degraded: bool = False,
    transport_degraded: bool = False,
    requirements_degraded: bool = False,
    status: str | None = None,
    mode: str = "full",
    target_day: int | None = None,
    target_section: str | None = None,
    preserve_user_edits: bool = True,
    expected_version_number: int | None = None,
    gen_items: list[dict[str, Any]] | None = None,
    gen_budgets: list[dict[str, Any]] | None = None,
    provider_results_metadata: dict[str, dict[str, Any]] | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any] | None:
    """
    Fenced Trip Store completion and persistence handler (Gaps B, C, D).
    Checks active correlation ID, verifies non-CANCELLED status, normalizes synthesis output,
    preserves user-edited itinerary items, maps status to COMPLETED or PARTIAL (never 'DONE'),
    creates immutable trip_versions snapshot, and appends completion outbox record.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, user_id, status, active_correlation_id, lock_version FROM trips WHERE (correlation_id = %s OR trip_id = %s OR active_correlation_id = %s) AND tenant_id = %s FOR UPDATE;",
                        (correlation_id, correlation_id, correlation_id, tenant_id),
                    )
                    t_row = await cur.fetchone()
                    if not t_row:
                        logger.warning(
                            f"Trip not found for correlation '{correlation_id}'; ignoring synthesis completion."
                        )
                        return None
                    (
                        real_trip_id,
                        _owner_id,
                        current_status,
                        active_cid,
                        current_lock,
                    ) = t_row[0], t_row[1], t_row[2], t_row[3], t_row[4]
                    if current_status in ("CANCELLED", "ARCHIVED"):
                        logger.warning(
                            f"Trip '{real_trip_id}' is in terminal status '{current_status}'; ignoring synthesis completion."
                        )
                        return None
                    if active_cid != correlation_id or current_status != "PLANNING":
                        logger.warning(
                            "Rejecting synthesis completion for trip %s: active correlation/status fence failed (active=%s, status=%s).",
                            real_trip_id,
                            active_cid,
                            current_status,
                        )
                        return None
                    if attempt_id:
                        await cur.execute(
                            """SELECT 1 FROM trip_workflow_attempts
                            WHERE attempt_id = %s AND tenant_id = %s AND trip_id = %s
                              AND correlation_id = %s
                              AND status IN ('QUEUED', 'RUNNING')
                            FOR UPDATE;""",
                            (attempt_id, tenant_id, real_trip_id, correlation_id),
                        )
                        if not await cur.fetchone():
                            logger.warning(
                                "Rejecting synthesis completion for trip %s: workflow attempt fence failed.",
                                real_trip_id,
                            )
                            return None
                    if expected_version_number is None or int(
                        expected_version_number
                    ) != int(current_lock):
                        logger.warning(
                            "Rejecting stale synthesis completion for trip %s: expected lock version %s, current lock version %s.",
                            real_trip_id,
                            expected_version_number,
                            current_lock,
                        )
                        return None
                    # Compute Phase 4 status mapping
                    final_status = (
                        "PARTIAL"
                        if (
                            flight_degraded
                            or hotel_degraded
                            or weather_degraded
                            or destination_degraded
                            or activities_degraded
                            or transport_degraded
                            or requirements_degraded
                        )
                        else "COMPLETED"
                    )
                    # Update trips record
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, flight_results, hotel_results, weather_results,
                            itinerary, final_response, flight_degraded, hotel_degraded,
                            weather_degraded, status, last_planned_at, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), 1, NOW(), NOW())
                        ON CONFLICT (trip_id, tenant_id) DO UPDATE SET
                            flight_results = EXCLUDED.flight_results,
                            hotel_results = EXCLUDED.hotel_results,
                            weather_results = EXCLUDED.weather_results,
                            itinerary = EXCLUDED.itinerary,
                            final_response = EXCLUDED.final_response,
                            flight_degraded = EXCLUDED.flight_degraded,
                            hotel_degraded = EXCLUDED.hotel_degraded,
                            weather_degraded = EXCLUDED.weather_degraded,
                            status = EXCLUDED.status,
                            planning_completed_at = NOW(),
                            active_correlation_id = NULL,
                            updated_at = NOW(),
                            lock_version = trips.lock_version + 1
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version;
                        """,
                        (
                            real_trip_id,
                            tenant_id,
                            user_id,
                            correlation_id,
                            correlation_id,
                            user_query,
                            flight_results,
                            hotel_results,
                            weather_results,
                            itinerary,
                            final_response,
                            flight_degraded,
                            hotel_degraded,
                            weather_degraded,
                            final_status,
                        ),
                    )
                    res_row = await cur.fetchone()
                    # Normalize structured items and budgets if not supplied
                    if not gen_items or not gen_budgets:
                        from services.synthesis_service.synthesizer import (
                            normalize_synthesis_output,
                        )

                        norm_items, norm_budgets = normalize_synthesis_output(
                            itinerary,
                            final_response,
                            flight_results,
                            hotel_results,
                            weather_results,
                        )
                        if not gen_items:
                            gen_items = norm_items
                        if not gen_budgets:
                            gen_budgets = norm_budgets
                    # Section 4.4 Merge Rules: Scope deletion and user-edit/lock protection
                    sec_cat_map = {
                        "flight": ["flight"],
                        "flights": ["flight"],
                        "hotel": ["hotel"],
                        "lodging": ["hotel"],
                        "accommodations": ["hotel"],
                        "activities": ["activity"],
                        "activity": ["activity"],
                        "weather": ["activity"],
                        "meals": ["meal"],
                        "meal": ["meal"],
                        "food": ["meal"],
                        "transit": ["transit"],
                        "transport": ["transit"],
                    }
                    if mode == "day" and target_day is not None:
                        await cur.execute(
                            "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                            (real_trip_id, tenant_id, target_day),
                        )
                    elif mode == "section" and target_section:
                        cats = sec_cat_map.get(target_section.lower(), [target_section])
                        await cur.execute(
                            "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND category = ANY(%s) AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                            (real_trip_id, tenant_id, cats),
                        )
                    elif mode == "full":
                        if preserve_user_edits:
                            await cur.execute(
                                "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND NOT (COALESCE(metadata #>> '{edit,is_user_edited}', 'false') = 'true' OR COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                                (real_trip_id, tenant_id),
                            )
                        else:
                            await cur.execute(
                                "DELETE FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND NOT (COALESCE(metadata #>> '{edit,locked_from_regeneration}', 'false') = 'true');",
                                (real_trip_id, tenant_id),
                            )
                    # Filter and insert generated items
                    for item in gen_items:
                        item_day = item.get("day_number", 1)
                        item_cat = item.get("category", "activity")
                        if mode == "day" and target_day is not None:
                            item_day = target_day
                        if mode == "section" and target_section:
                            cats = sec_cat_map.get(
                                target_section.lower(), [target_section]
                            )
                            if item_cat not in cats:
                                continue
                        item_id = f"item_{uuid.uuid4().hex[:12]}"
                        meta = {
                            "edit": {
                                "is_user_edited": False,
                                "locked_from_regeneration": False,
                            },
                            "generation": {
                                "workflow_correlation_id": correlation_id,
                                "workflow_attempt_id": attempt_id,
                                "domain": item.get("domain") or item_cat,
                                "mode": mode,
                                "target_day": target_day,
                                "target_section": target_section,
                                "generated_at": datetime.now(UTC).isoformat(),
                            },
                        }
                        await cur.execute(
                            """
                            INSERT INTO itinerary_items (
                                item_id, trip_id, tenant_id, day_number, sort_order, title,
                                description, category, start_time, end_time, location_name,
                                latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW(), NOW());
                            """,
                            (
                                item_id,
                                real_trip_id,
                                tenant_id,
                                item_day,
                                item.get("sort_order", 1),
                                item.get("title", "Generated Activity")[:255],
                                item.get("description", ""),
                                item_cat,
                                item.get("start_time"),
                                item.get("end_time"),
                                item.get("location_name"),
                                item.get("latitude"),
                                item.get("longitude"),
                                float(item.get("estimated_cost", 0.0)),
                                item.get("currency", "USD"),
                                item.get("booking_reference"),
                                json.dumps(meta),
                            ),
                        )
                    # Rebalance every affected day after generated rows are merged with preserved manual rows.
                    await cur.execute(
                        "SELECT DISTINCT day_number FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s ORDER BY day_number;",
                        (real_trip_id, tenant_id),
                    )
                    for (affected_day,) in await cur.fetchall():
                        await cur.execute(
                            "UPDATE itinerary_items SET sort_order = sort_order + 1000000 WHERE trip_id = %s AND tenant_id = %s AND day_number = %s;",
                            (real_trip_id, tenant_id, affected_day),
                        )
                        await cur.execute(
                            """
                            WITH ranked AS (
                                SELECT item_id, ROW_NUMBER() OVER (ORDER BY sort_order, created_at, item_id) AS new_sort
                                FROM itinerary_items WHERE trip_id = %s AND tenant_id = %s AND day_number = %s
                            )
                            UPDATE itinerary_items i SET sort_order = ranked.new_sort, updated_at = NOW()
                            FROM ranked WHERE i.item_id = ranked.item_id;
                            """,
                            (real_trip_id, tenant_id, affected_day),
                        )
                    # Rule 9: Budget protection - update or insert budget entries
                    await cur.execute(
                        "SELECT entry_id, category, allocated_amount, actual_amount, notes FROM budget_entries WHERE trip_id = %s AND tenant_id = %s;",
                        (real_trip_id, tenant_id),
                    )
                    existing_budgets = {
                        b[1]: {
                            "entry_id": b[0],
                            "allocated": float(b[2] or 0.0),
                            "actual": float(b[3] or 0.0),
                            "notes": b[4] or "",
                        }
                        for b in await cur.fetchall()
                    }
                    for b_item in gen_budgets:
                        cat = b_item.get("category", "misc")
                        if mode == "day":
                            continue
                        if mode == "section":
                            sec_key = (target_section or "").lower()
                            budget_scope = {
                                "flight": {"flight", "flights"},
                                "flights": {"flight", "flights"},
                                "hotel": {"hotel", "lodging"},
                                "lodging": {"hotel", "lodging"},
                                "accommodations": {"hotel", "lodging"},
                                "activity": {"activity", "activities"},
                                "activities": {"activity", "activities"},
                                "meal": {"meal", "food"},
                                "meals": {"meal", "food"},
                                "food": {"meal", "food"},
                                "transit": {"transit", "transport"},
                                "transport": {"transit", "transport"},
                            }.get(sec_key, {sec_key})
                            if str(cat).lower() not in budget_scope:
                                continue
                        alloc = float(b_item.get("allocated_amount", 0.0))
                        if cat in existing_budgets:
                            eb = existing_budgets[cat]
                            # Protect actual amounts and manual allocations
                            if eb["actual"] > 0.0 or "manual" in eb["notes"].lower():
                                continue
                            if alloc > 0.0 or mode == "full":
                                await cur.execute(
                                    "UPDATE budget_entries SET allocated_amount = %s, updated_at = NOW() WHERE entry_id = %s AND tenant_id = %s;",
                                    (alloc, eb["entry_id"], tenant_id),
                                )
                        else:
                            entry_id = f"bud_{uuid.uuid4().hex[:12]}"
                            await cur.execute(
                                """
                                INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                                VALUES (%s, %s, %s, %s, %s, 0.0, %s, %s, NOW(), NOW());
                                """,
                                (
                                    entry_id,
                                    real_trip_id,
                                    tenant_id,
                                    cat,
                                    alloc,
                                    b_item.get("currency", "USD"),
                                    b_item.get(
                                        "notes", f"Initial allocation for {cat}"
                                    ),
                                ),
                            )
                    # Persist only provider metadata carried through the synthesis barrier.
                    # Never invent provider identities, latency, or live status from domain names.
                    provider_results_metadata = provider_results_metadata or {}
                    for dom, metadata in provider_results_metadata.items():
                        if not isinstance(metadata, dict):
                            continue
                        provider_id = metadata.get("provider_id") or "unknown"
                        provider_name = (
                            metadata.get("provider_name")
                            or metadata.get("source")
                            or provider_id
                        )
                        fetch_status = (
                            metadata.get("status")
                            or metadata.get("fetch_status")
                            or "unknown"
                        )
                        event_id = metadata.get("event_id")
                        attempt_id = metadata.get("attempt_id")
                        stable_key = (
                            metadata.get("idempotency_key")
                            or f"{event_id or correlation_id}:{dom}"
                        )
                        prov_id = f"prov_{uuid.uuid4().hex[:12]}"
                        await cur.execute(
                            """INSERT INTO provider_provenance (
                                provenance_id, trip_id, tenant_id, provider_name, domain,
                                fetch_status, latency_ms, raw_payload_hash, fetched_at,
                                correlation_id, attempt_id, event_id, provider_id, expires_at,
                                source_url, freshness_seconds, metadata, idempotency_key
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                                      COALESCE(%s::timestamptz, NOW()), %s, %s, %s, %s,
                                      %s::timestamptz, %s, %s, %s::jsonb, %s)
                            ON CONFLICT (tenant_id, idempotency_key)
                            WHERE idempotency_key IS NOT NULL DO NOTHING;""",
                            (
                                prov_id,
                                real_trip_id,
                                tenant_id,
                                provider_name,
                                dom,
                                fetch_status,
                                metadata.get("latency_ms"),
                                metadata.get("raw_payload_hash")
                                or metadata.get("payload_hash"),
                                metadata.get("fetched_at"),
                                correlation_id,
                                attempt_id,
                                event_id,
                                provider_id,
                                metadata.get("expires_at"),
                                metadata.get("source_url"),
                                metadata.get("freshness_seconds"),
                                json.dumps(metadata),
                                stable_key,
                            ),
                        )
                        usage_id = f"pusg_{uuid.uuid4().hex[:14]}"
                        await cur.execute(
                            """INSERT INTO provider_usage (
                                usage_id, tenant_id, trip_id, correlation_id, attempt_id, event_id,
                                provider_id, provider_name, domain, operation, outcome, latency_ms,
                                retry_count, pricing_model, estimated_cost, actual_cost, currency,
                                quality_score, fetched_at, expires_at, idempotency_key
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                      %s, %s, %s, %s, %s::timestamptz, %s::timestamptz, %s)
                            ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;""",
                            (
                                usage_id,
                                tenant_id,
                                real_trip_id,
                                correlation_id,
                                attempt_id,
                                event_id,
                                provider_id,
                                provider_name,
                                dom,
                                metadata.get("operation", "search"),
                                fetch_status,
                                metadata.get("latency_ms"),
                                int(metadata.get("retry_count", 0)),
                                metadata.get("pricing_model", "unknown"),
                                metadata.get("estimated_cost"),
                                metadata.get("actual_cost"),
                                metadata.get("currency"),
                                metadata.get("quality_score"),
                                metadata.get("fetched_at"),
                                metadata.get("expires_at"),
                                stable_key,
                            ),
                        )
                        await cur.execute(
                            "SELECT usage_id FROM provider_usage WHERE tenant_id = %s AND idempotency_key = %s;",
                            (tenant_id, stable_key),
                        )
                        persisted_usage = await cur.fetchone()
                        if persisted_usage:
                            usage_id = persisted_usage[0]
                        quality_score = metadata.get("quality_score")
                        if quality_score is not None:
                            components = (
                                metadata.get("quality_components")
                                or metadata.get("component_scores")
                                or {}
                            )
                            reason_codes = metadata.get("quality_reason_codes") or []
                            await cur.execute(
                                """INSERT INTO provider_quality_observations (
                                    observation_id, tenant_id, trip_id, usage_id, provider_id, domain,
                                    operation, total_score, component_scores, reason_codes, evidence_refs,
                                    schema_version, observed_at, idempotency_key
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                                          %s::jsonb, %s, COALESCE(%s::timestamptz, NOW()), %s)
                                ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;""",
                                (
                                    f"pq_{uuid.uuid4().hex[:14]}",
                                    tenant_id,
                                    real_trip_id,
                                    usage_id,
                                    provider_id,
                                    dom,
                                    metadata.get("operation", "search"),
                                    max(0.0, min(1.0, float(quality_score))),
                                    json.dumps(components),
                                    json.dumps(reason_codes),
                                    json.dumps(metadata.get("evidence_refs") or []),
                                    metadata.get("schema_version", "1.0"),
                                    metadata.get("fetched_at"),
                                    f"{stable_key}:quality",
                                ),
                            )
                    # Create Version Snapshot
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"AI synthesis completed ({final_status})",
                        conn=conn,
                        source_kind="ai_generation",
                    )
                    # Update workflow attempts
                    await cur.execute(
                        "UPDATE trip_workflow_attempts SET status = %s, completed_at = NOW(), updated_at = NOW() WHERE correlation_id = %s AND trip_id = %s AND tenant_id = %s AND status IN ('QUEUED', 'RUNNING');",
                        (final_status, correlation_id, real_trip_id, tenant_id),
                    )
                    # Record trip_event & outbox completion event
                    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": correlation_id,
                        "status": final_status,
                        "flight_degraded": flight_degraded,
                        "hotel_degraded": hotel_degraded,
                        "weather_degraded": weather_degraded,
                        "workflow_mode": mode,
                        "target_day": target_day,
                        "target_section": target_section,
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/trip-store",
                        "type": "com.travelbrain.trip.synthesis.completed.v1",
                        "subject": correlation_id,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            correlation_id,
                            "com.travelbrain.synthesis.completed.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            correlation_id,
                            "stream:travel:synthesis:completed",
                            "com.travelbrain.trip.synthesis.completed.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    return {
                        "trip_id": res_row[0],
                        "tenant_id": res_row[1],
                        "user_id": res_row[2],
                        "correlation_id": res_row[3],
                        "status": res_row[4],
                        "lock_version": res_row[5],
                    }
    # In-memory fallback
    t_entry = None
    for t in _in_memory_db["trips"].values():
        if t.get("tenant_id") == tenant_id and (
            t.get("active_correlation_id") == correlation_id
            or t.get("correlation_id") == correlation_id
            or t.get("trip_id") == correlation_id
        ):
            t_entry = t
            break
    if not t_entry:
        return None
    final_status = (
        "PARTIAL"
        if (
            flight_degraded
            or hotel_degraded
            or weather_degraded
            or destination_degraded
            or activities_degraded
            or transport_degraded
            or requirements_degraded
        )
        else "COMPLETED"
    )
    t_entry["status"] = final_status
    t_entry["flight_results"] = flight_results
    t_entry["hotel_results"] = hotel_results
    t_entry["weather_results"] = weather_results
    t_entry["destination_results"] = destination_results
    t_entry["activities_results"] = activities_results
    t_entry["transport_results"] = transport_results
    t_entry["requirements_results"] = requirements_results
    for domain_name, metadata in (provider_results_metadata or {}).items():
        if not isinstance(metadata, dict):
            continue
        stable_key = (
            metadata.get("idempotency_key")
            or f"{metadata.get('event_id') or correlation_id}:{domain_name}"
        )
        if not any(
            row.get("tenant_id") == tenant_id
            and row.get("idempotency_key") == stable_key
            for row in _in_memory_db["provider_provenance"]
        ):
            _in_memory_db["provider_provenance"].append(
                {
                    "provenance_id": f"prov_{uuid.uuid4().hex[:12]}",
                    "trip_id": t_entry["trip_id"],
                    "tenant_id": tenant_id,
                    "provider_name": metadata.get("provider_name")
                    or metadata.get("source")
                    or metadata.get("provider_id")
                    or "unknown",
                    "provider_id": metadata.get("provider_id"),
                    "domain": domain_name,
                    "fetch_status": metadata.get("status", "unknown"),
                    "latency_ms": metadata.get("latency_ms"),
                    "raw_payload_hash": metadata.get("raw_payload_hash")
                    or metadata.get("payload_hash"),
                    "fetched_at": metadata.get("fetched_at"),
                    "expires_at": metadata.get("expires_at"),
                    "metadata": metadata,
                    "idempotency_key": stable_key,
                }
            )
        if not any(
            row.get("tenant_id") == tenant_id
            and row.get("idempotency_key") == stable_key
            for row in _in_memory_db["provider_usage"]
        ):
            _in_memory_db["provider_usage"].append(
                {
                    "usage_id": f"pusg_{uuid.uuid4().hex[:14]}",
                    "tenant_id": tenant_id,
                    "trip_id": t_entry["trip_id"],
                    "correlation_id": correlation_id,
                    "attempt_id": metadata.get("attempt_id"),
                    "event_id": metadata.get("event_id"),
                    "provider_id": metadata.get("provider_id") or "unknown",
                    "provider_name": metadata.get("provider_name")
                    or metadata.get("source"),
                    "domain": domain_name,
                    "operation": metadata.get("operation", "search"),
                    "outcome": metadata.get("status", "unknown"),
                    "latency_ms": metadata.get("latency_ms"),
                    "estimated_cost": metadata.get("estimated_cost"),
                    "actual_cost": metadata.get("actual_cost"),
                    "currency": metadata.get("currency"),
                    "quality_score": metadata.get("quality_score"),
                    "idempotency_key": stable_key,
                }
            )
    t_entry["itinerary"] = itinerary
    t_entry["final_response"] = final_response
    t_entry["active_correlation_id"] = None
    t_entry["lock_version"] = t_entry.get("lock_version", 1) + 1
    return {
        "trip_id": t_entry["trip_id"],
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": correlation_id,
        "status": final_status,
        "lock_version": t_entry["lock_version"],
    }


async def db_can_access_trip(
    user_id: str, trip_id: str, tenant_id: str, action: str = "read"
) -> bool:
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        return False
    if trip.get("tenant_id") != tenant_id:
        return False
    if trip.get("user_id") == user_id:
        return True
    canonical_trip_id = trip.get("trip_id") or (
        trip_id if trip_id.startswith("trip_") else f"trip_{trip_id}"
    )
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT permission_level FROM trip_shares WHERE trip_id=%s AND grantee_id=%s AND (expires_at IS NULL OR expires_at > NOW());",
                        (canonical_trip_id, user_id),
                    )
                    share = await cur.fetchone()
                    allowed_levels = {
                        "read": {"read", "write", "admin"},
                        "write": {"write", "admin"},
                        "edit": {"write", "admin"},
                        "plan": {"write", "admin"},
                        "cancel": {"admin"},
                        "delete": {"admin"},
                        "share": {"admin"},
                        "archive": {"admin"},
                        "restore": {"admin"},
                    }
                    if share and share[0] in allowed_levels.get(action, set()):
                        return True
                    await cur.execute(
                        "SELECT role FROM trip_collaborators WHERE trip_id=%s AND user_id=%s;",
                        (canonical_trip_id, user_id),
                    )
                    collab = await cur.fetchone()
                    if collab:
                        c_role = collab[0]
                        collab_allowed = {
                            "read": {"viewer", "editor", "co_owner", "admin", "owner"},
                            "write": {"editor", "co_owner", "admin", "owner"},
                            "edit": {"editor", "co_owner", "admin", "owner"},
                            "plan": {"editor", "co_owner", "admin", "owner"},
                            "cancel": {"co_owner", "admin", "owner"},
                            "share": {"co_owner", "admin", "owner"},
                            "delete": {"co_owner", "owner", "admin"},
                            "archive": {"co_owner", "admin", "owner"},
                            "restore": {"co_owner", "admin", "owner"},
                        }
                        if c_role in collab_allowed.get(action, set()):
                            return True
                    await cur.execute(
                        "SELECT permissions FROM delegated_permissions WHERE delegate_user_id=%s AND resource_type='trip' AND resource_id IN (%s, %s) AND expires_at > NOW();",
                        (user_id, canonical_trip_id, trip_id),
                    )
                    for row in await cur.fetchall():
                        permissions = (
                            row[0] if isinstance(row[0], list) else json.loads(row[0])
                        )
                        if (
                            action in permissions
                            or (action == "read" and "write" in permissions)
                            or "manage" in permissions
                        ):
                            return True
                return False
    for share in _in_memory_db["trip_shares"].values():
        if share.get("trip_id") == trip_id and share.get("grantee_id") == user_id:
            expiry = share.get("expires_at")
            if not expiry or str(expiry) > datetime.now(UTC).isoformat():
                level = share.get("permission_level", "read")
                if level in {"admin", "write", "read"} and action == "read":
                    return True
                if level in {"admin", "write"} and action == "write":
                    return True
                if level == "admin" and action in ("share", "delete"):
                    return True
    for delegation in _in_memory_db["delegated_permissions"].values():
        if (
            delegation.get("resource_type") == "trip"
            and delegation.get("resource_id") == trip_id
            and delegation.get("delegate_user_id") == user_id
        ):
            expiry = delegation.get("expires_at")
            try:
                expires_at = datetime.fromisoformat(str(expiry)) if expiry else None
            except ValueError:
                expires_at = None
            if expires_at and expires_at > datetime.now(UTC):
                permissions = delegation.get("permissions", [])
                if (
                    action in permissions
                    or (action == "read" and "write" in permissions)
                    or "manage" in permissions
                ):
                    return True
    return False


async def get_trip_by_id(
    correlation_id: str,
    tenant_id: str,
    replica: bool = False,
    include_deleted: bool = False,
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                               user_query, title, destination, departure_city, start_date, end_date,
                               currency, flight_results, hotel_results, weather_results, itinerary,
                               final_response, flight_degraded, hotel_degraded, weather_degraded, status,
                               planning_attempt_count, planning_started_at, planning_completed_at,
                               last_failed_at, cancelled_at, archived_at, archived_from_status, deleted_at,
                               last_error_code, last_error_message, lock_version, updated_by, created_at, updated_at
                        FROM trips
                        WHERE (
                            correlation_id = %s OR trip_id = %s OR active_correlation_id = %s
                            OR EXISTS (
                                SELECT 1 FROM trip_workflow_attempts a
                                WHERE a.trip_id = trips.trip_id
                                  AND a.tenant_id = trips.tenant_id
                                  AND a.correlation_id = %s
                            )
                        )
                          AND tenant_id = %s
                          AND (deleted_at IS NULL OR %s = TRUE);
                        """,
                        (
                            correlation_id,
                            correlation_id,
                            correlation_id,
                            correlation_id,
                            tenant_id,
                            include_deleted,
                        ),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "trip_id": row[0],
                            "tenant_id": row[1],
                            "user_id": row[2],
                            "correlation_id": row[3],
                            "active_correlation_id": row[4],
                            "user_query": row[5] or "",
                            "title": row[6] or f"Trip {row[0][-6:]}",
                            "destination": row[7],
                            "departure_city": row[8],
                            "start_date": str(row[9]) if row[9] else None,
                            "end_date": str(row[10]) if row[10] else None,
                            "currency": row[11] or "USD",
                            "flight_results": row[12] or "",
                            "hotel_results": row[13] or "",
                            "weather_results": row[14] or "",
                            "itinerary": row[15] or "",
                            "final_response": row[16] or "",
                            "flight_degraded": bool(row[17]),
                            "hotel_degraded": bool(row[18]),
                            "weather_degraded": bool(row[19]),
                            "status": row[20],
                            "planning_attempt_count": row[21] or 0,
                            "planning_started_at": str(row[22]) if row[22] else None,
                            "planning_completed_at": str(row[23]) if row[23] else None,
                            "last_failed_at": str(row[24]) if row[24] else None,
                            "cancelled_at": str(row[25]) if row[25] else None,
                            "archived_at": str(row[26]) if row[26] else None,
                            "archived_from_status": row[27],
                            "deleted_at": str(row[28]) if row[28] else None,
                            "last_error_code": row[29],
                            "last_error_message": row[30],
                            "lock_version": row[31] or 1,
                            "updated_by": row[32],
                            "created_at": str(row[33]),
                            "updated_at": str(row[34]) if row[34] else str(row[33]),
                        }
                    return None
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (
                t.get("trip_id") == correlation_id
                or t.get("correlation_id") == correlation_id
                or t.get("active_correlation_id") == correlation_id
            )
            and t.get("tenant_id") == tenant_id
            and (include_deleted or t.get("deleted_at") is None)
        ):
            return t
    return None


async def db_list_user_trips(
    user_id: str,
    tenant_id: str,
    limit: int | None = None,
    cursor: str | None = None,
    status: str | None = None,
    replica: bool = True,
) -> dict[str, Any] | list[dict[str, Any]]:
    trips: list[dict[str, Any]] = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    query = (
                        "SELECT trip_id, tenant_id, user_id, correlation_id, user_query, status, created_at "
                        "FROM trips WHERE ("
                        "user_id = %s "
                        "OR trip_id IN (SELECT trip_id FROM trip_shares WHERE grantee_id = %s AND (expires_at IS NULL OR expires_at > NOW())) "
                        "OR trip_id IN (SELECT trip_id FROM trip_collaborators WHERE user_id = %s)"
                        ") AND tenant_id = %s AND deleted_at IS NULL"
                    )
                    params: list[Any] = [user_id, user_id, user_id, tenant_id]
                    if status:
                        query += " AND status = %s"
                        params.append(status.upper())
                    if cursor:
                        query += " AND created_at < %s"
                        params.append(cursor)
                    query += " ORDER BY created_at DESC"
                    if limit:
                        query += " LIMIT %s"
                        params.append(limit)
                    await cur.execute(query, tuple(params))
                    rows = await cur.fetchall()
                    for r in rows:
                        trips.append(
                            {
                                "trip_id": r[0],
                                "tenant_id": r[1],
                                "user_id": r[2],
                                "correlation_id": r[3],
                                "user_query": r[4],
                                "status": r[5],
                                "created_at": str(r[6]),
                            }
                        )
                    next_cursor = (
                        str(trips[-1]["created_at"])
                        if (limit and len(trips) == limit and trips)
                        else None
                    )
                    if limit is not None or cursor is not None or status is not None:
                        return {
                            "trips": trips,
                            "items": trips,
                            "next_cursor": next_cursor,
                        }
                    return {"trips": trips}
    for t in _in_memory_db["trips"].values():
        if (
            (
                t.get("user_id") == user_id
                or db_can_access_trip_sync_memory(user_id, t.get("trip_id"))
            )
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            if status and t.get("status") != status.upper():
                continue
            trips.append(t)
    if limit is not None or cursor is not None or status is not None:
        return {"trips": trips, "items": trips, "next_cursor": None}
    return {"trips": trips}


def db_can_access_trip_sync_memory(user_id: str, trip_id: str) -> bool:
    for s in _in_memory_db["trip_shares"].values():
        if s.get("trip_id") == trip_id and s.get("grantee_id") == user_id:
            return True
    return False


async def db_add_trip_collaborator(
    trip_id: str,
    user_id: str,
    role: str = "viewer",
    invited_by: str = "system",
    tenant_id: str = "default",
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trip_collaborators (trip_id, user_id, tenant_id, role, invited_by) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT (trip_id, user_id) DO UPDATE SET role = EXCLUDED.role;",
                        (trip_id, user_id, tenant_id, role, invited_by),
                    )
                return
    _in_memory_db["trip_collaborators"].append(
        {
            "trip_id": trip_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "role": role,
            "invited_by": invited_by,
        }
    )


async def db_get_trip_collaborators(
    trip_id: str, tenant_id: str = "default", replica: bool = True
) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id, replica=replica) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, user_id, tenant_id, role, invited_by, created_at "
                        "FROM trip_collaborators WHERE trip_id = %s;",
                        (trip_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "trip_id": r[0],
                            "user_id": r[1],
                            "tenant_id": r[2],
                            "role": r[3],
                            "invited_by": r[4],
                            "created_at": str(r[5]) if r[5] else None,
                        }
                        for r in rows
                    ]
    return [
        c for c in _in_memory_db["trip_collaborators"] if c.get("trip_id") == trip_id
    ]


async def db_remove_trip_collaborator(
    trip_id: str, user_id: str, tenant_id: str = "default"
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM trip_collaborators WHERE trip_id = %s AND user_id = %s;",
                        (trip_id, user_id),
                    )
                return
    _in_memory_db["trip_collaborators"] = [
        c
        for c in _in_memory_db["trip_collaborators"]
        if not (c.get("trip_id") == trip_id and c.get("user_id") == user_id)
    ]


async def db_create_draft_trip(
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
) -> dict[str, Any]:
    """
    Synchronously creates a DRAFT trip row, version 1 snapshot, trip_event, and outbox record
    in a single PostgreSQL transaction (Gap A).
    """
    cid = f"cid_{uuid.uuid4().hex[:12]}"
    trip_id = f"trip_{cid}"
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_json = json.dumps(metadata or {})
    s_date = str(start_date) if start_date else None
    e_date = str(end_date) if end_date else None
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            trip_id,
                            tenant_id,
                            user_id,
                            cid,
                            None,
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
                    row = await cur.fetchone()
                    trip_dict = {
                        "trip_id": row[0],
                        "tenant_id": row[1],
                        "user_id": row[2],
                        "correlation_id": row[3],
                        "active_correlation_id": None,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "start_date": s_date,
                        "end_date": e_date,
                        "currency": currency,
                        "metadata": metadata or {},
                        "status": row[4],
                        "lock_version": row[5],
                        "created_at": str(row[6]),
                        "updated_at": str(row[7]),
                    }
                    # Create version 1 snapshot
                    await db_create_trip_version(
                        tenant_id,
                        trip_id,
                        user_id,
                        "Initial Draft Creation",
                        conn=conn,
                        source_kind="initial_draft",
                    )
                    # Write trip event & outbox
                    payload_dict = {
                        "trip_id": trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": cid,
                        "title": title,
                        "user_query": user_query,
                        "destination": destination,
                        "departure_city": departure_city,
                        "status": "DRAFT",
                        "created_at": str(row[6]),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": cid,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(payload_dict),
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
                            json.dumps(ce_payload),
                        ),
                    )
                    return trip_dict
    t_dict = {
        "trip_id": trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": cid,
        "active_correlation_id": None,
        "title": title,
        "user_query": user_query,
        "destination": destination,
        "departure_city": departure_city,
        "start_date": s_date,
        "end_date": e_date,
        "currency": currency,
        "metadata": metadata or {},
        "status": "DRAFT",
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][trip_id] = t_dict
    return t_dict


async def require_trip_permission(
    user_id: str, trip_id: str, tenant_id: str, action: str = "read"
) -> dict[str, Any]:
    """
    Centralized resource authorization helper (Gap E & Section 3.3).
    Resolves trips.user_id as conceptual owner, maps trip_collaborators roles (co_owner, editor, viewer)
    and trip_shares permissions, enforcing strict action-level access control.
    Returns 404 (NotFoundError) for inaccessible or missing trips to prevent resource enumeration.
    Returns 403 (AuthorizationError) only after resource visibility is confirmed.
    """
    trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not trip:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    if trip.get("tenant_id") != tenant_id:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    if trip.get("deleted_at") is not None:
        raise NotFoundError(f"Trip '{trip_id}' not found")
    role: str | None = None
    if trip.get("user_id") == user_id:
        role = "owner"
    else:
        canonical_trip_id = trip.get("trip_id") or trip_id
        pool = await init_db_pool()
        if pool is not None:
            async with get_tenant_conn(tenant_id) as conn:
                if conn:
                    async with conn.cursor() as cur:
                        # 1. Check trip_collaborators
                        await cur.execute(
                            "SELECT role FROM trip_collaborators WHERE trip_id = %s AND user_id = %s AND tenant_id = %s;",
                            (canonical_trip_id, user_id, tenant_id),
                        )
                        collab = await cur.fetchone()
                        if collab:
                            c_role = str(collab[0]).lower().strip()
                            if c_role in ("admin", "owner"):
                                role = "co_owner"
                            elif c_role in ("co_owner", "editor", "viewer"):
                                role = c_role
                            else:
                                role = "viewer"
                        else:
                            # 2. Check legacy trip_shares
                            await cur.execute(
                                "SELECT permission_level FROM trip_shares WHERE trip_id = %s AND grantee_id = %s AND (expires_at IS NULL OR expires_at > NOW());",
                                (canonical_trip_id, user_id),
                            )
                            share = await cur.fetchone()
                            if share:
                                share_perm = str(share[0]).lower().strip()
                                if share_perm in ("admin", "owner", "co_owner"):
                                    role = "co_owner"
                                elif share_perm in ("write", "editor"):
                                    role = "editor"
                                else:
                                    role = "viewer"
        else:
            # Fallback check in memory
            for c in _in_memory_db.get("trip_collaborators", []):
                if (
                    c.get("trip_id") == canonical_trip_id
                    and c.get("user_id") == user_id
                ):
                    role = c.get("role")
                    break
    if role is None:
        # Resource is not visible to user -> 404 to avoid enumeration
        raise NotFoundError(f"Trip '{trip_id}' not found")
    action_clean = action.lower().strip()
    action_map = {
        "read": {"viewer", "editor", "co_owner", "owner", "admin"},
        "edit": {"editor", "co_owner", "owner", "admin"},
        "plan": {"editor", "co_owner", "owner", "admin"},
        "retry": {"editor", "co_owner", "owner", "admin"},
        "cancel": {"co_owner", "owner", "admin"},
        "archive": {"co_owner", "owner", "admin"},
        "restore": {"co_owner", "owner", "admin"},
        "delete": {"co_owner", "owner", "admin"},
        "share": {"co_owner", "owner", "admin"},
        "duplicate": {"editor", "co_owner", "owner", "admin"},
        "restore_version": {"editor", "co_owner", "owner", "admin"},
    }
    allowed_roles = action_map.get(action_clean, {"owner", "co_owner", "admin"})
    if role not in allowed_roles:
        raise AuthorizationError(
            f"User '{user_id}' with role '{role}' is not authorized to perform '{action}' on trip '{trip_id}'"
        )
    return trip


async def db_archive_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    """
    Archives a trip, recording its pre-archive status (Section 3.5).
    Enforces atomic transition, version snapshot, trip_events and outbox.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, archived_from_status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, current_status = row[0], row[1]
                    if current_status in ("PLANNING", "EDITING"):
                        raise ValueError(
                            f"Cannot archive trip while in state '{current_status}'"
                        )
                    res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status=[
                            "DRAFT",
                            "PARTIAL",
                            "COMPLETED",
                            "FAILED",
                            "CANCELLED",
                        ],
                        new_status="ARCHIVED",
                        actor_user_id=user_id,
                        event_type="com.travelbrain.trip.archived.v1",
                        event_payload={
                            "action": "archive",
                            "archived_from_status": current_status,
                        },
                        archived_from_status=current_status,
                        conn=conn,
                        outbox_stream="stream:travel:trip:events",
                        outbox_event_type="com.travelbrain.trip.archived.v1",
                        version_summary=f"Archived trip from status {current_status}",
                        version_source_kind="archive",
                    )
                    return {
                        "trip_id": res["trip_id"],
                        "correlation_id": res["correlation_id"],
                        "status": res["status"],
                        "lock_version": res["lock_version"],
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            curr = t.get("status")
            if curr in ("PLANNING", "EDITING"):
                raise ValueError(f"Cannot archive trip while in state '{curr}'")
            res = await transition_trip(
                tenant_id=tenant_id,
                trip_id=t["trip_id"],
                expected_status=[
                    "DRAFT",
                    "PARTIAL",
                    "COMPLETED",
                    "FAILED",
                    "CANCELLED",
                ],
                new_status="ARCHIVED",
                actor_user_id=user_id,
                archived_from_status=curr,
            )
            return {
                "trip_id": res["trip_id"],
                "correlation_id": res["correlation_id"],
                "status": res["status"],
                "lock_version": res["lock_version"],
            }
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_restore_trip(tenant_id: str, trip_id: str, user_id: str) -> dict[str, Any]:
    """
    Restores an archived trip to its prior status or DRAFT (Section 3.5).
    Enforces atomic transition, version snapshot, trip_events and outbox.
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "SELECT trip_id, status, archived_from_status FROM trips WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL FOR UPDATE;",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, curr_status, archived_from = row[0], row[1], row[2]
                    if curr_status != "ARCHIVED":
                        raise ValueError(
                            f"Trip is not archived (current status: '{curr_status}')"
                        )
                    restore_status = archived_from or "DRAFT"
                    if restore_status in ("PLANNING", "EDITING"):
                        restore_status = "PARTIAL"
                    res = await transition_trip(
                        tenant_id=tenant_id,
                        trip_id=real_trip_id,
                        expected_status="ARCHIVED",
                        new_status=restore_status,
                        actor_user_id=user_id,
                        event_type="com.travelbrain.trip.restored.v1",
                        event_payload={
                            "action": "restore",
                            "restored_to_status": restore_status,
                        },
                        conn=conn,
                        outbox_stream="stream:travel:trip:events",
                        outbox_event_type="com.travelbrain.trip.restored.v1",
                        version_summary=f"Restored trip to status {restore_status}",
                        version_source_kind="restore",
                    )
                    return {
                        "trip_id": res["trip_id"],
                        "correlation_id": res["correlation_id"],
                        "status": res["status"],
                        "lock_version": res["lock_version"],
                    }
    # In-memory fallback
    for t in _in_memory_db["trips"].values():
        if (
            (t.get("trip_id") == trip_id or t.get("correlation_id") == trip_id)
            and t.get("tenant_id") == tenant_id
            and t.get("deleted_at") is None
        ):
            curr = t.get("status")
            if curr != "ARCHIVED":
                raise ValueError(f"Trip is not archived (current status: '{curr}')")
            restore_status = t.get("archived_from_status") or "DRAFT"
            if restore_status in ("PLANNING", "EDITING"):
                restore_status = "PARTIAL"
            res = await transition_trip(
                tenant_id=tenant_id,
                trip_id=t["trip_id"],
                expected_status="ARCHIVED",
                new_status=restore_status,
                actor_user_id=user_id,
            )
            return {
                "trip_id": res["trip_id"],
                "correlation_id": res["correlation_id"],
                "status": res["status"],
                "lock_version": res["lock_version"],
            }
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_duplicate_trip(
    tenant_id: str, trip_id: str, user_id: str
) -> dict[str, Any]:
    """
    Deep clones a trip as a new DRAFT within a single transaction (Section 3.5).
    Clones metadata, itinerary items, budget entries, creates version 1 snapshot, writes event and outbox.
    """
    source_trip = await get_trip_by_id(trip_id, tenant_id=tenant_id)
    if not source_trip:
        raise KeyError(f"Trip '{trip_id}' not found")
    new_cid = f"cid_{uuid.uuid4().hex[:12]}"
    new_trip_id = f"trip_{new_cid}"
    new_title = f"{source_trip.get('title', 'Trip')} (Copy)"
    source_canonical_id = source_trip.get("trip_id") or trip_id
    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
    meta_dict = {
        "source_trip_id": source_canonical_id,
        **(source_trip.get("metadata") or {}),
    }
    meta_json = json.dumps(meta_dict)
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO user_profiles (user_id, tenant_id, email, status)
                        VALUES (%s, %s, %s, 'active')
                        ON CONFLICT (user_id) DO NOTHING;
                        """,
                        (user_id, tenant_id, f"{user_id}@travelbrain.local"),
                    )
                    await cur.execute(
                        """
                        INSERT INTO trips (
                            trip_id, tenant_id, user_id, correlation_id, active_correlation_id,
                            user_query, status, title, destination, departure_city, start_date, end_date,
                            currency, metadata, lock_version, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s, %s, %s, %s, %s, %s, %s::jsonb, 1, NOW(), NOW())
                        RETURNING trip_id, tenant_id, user_id, correlation_id, status, lock_version, created_at, updated_at;
                        """,
                        (
                            new_trip_id,
                            tenant_id,
                            user_id,
                            new_cid,
                            None,
                            source_trip.get("user_query", ""),
                            new_title,
                            source_trip.get("destination"),
                            source_trip.get("departure_city"),
                            source_trip.get("start_date"),
                            source_trip.get("end_date"),
                            source_trip.get("currency", "USD"),
                            meta_json,
                        ),
                    )
                    row = await cur.fetchone()
                    # Copy itinerary items
                    await cur.execute(
                        """
                        INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, created_at, updated_at)
                        SELECT f'item_' || md5(random()::text || clock_timestamp()::text), %s, tenant_id, day_number, sort_order, title, description, category, start_time, end_time, location_name, latitude, longitude, estimated_cost, currency, booking_reference, metadata, NOW(), NOW()
                        FROM itinerary_items
                        WHERE trip_id = %s AND tenant_id = %s;
                        """,
                        (new_trip_id, source_canonical_id, tenant_id),
                    )
                    # Copy budget entries
                    await cur.execute(
                        """
                        INSERT INTO budget_entries (entry_id, trip_id, tenant_id, category, allocated_amount, actual_amount, currency, notes, created_at, updated_at)
                        SELECT f'bud_' || md5(random()::text || clock_timestamp()::text), %s, tenant_id, category, allocated_amount, actual_amount, currency, notes, NOW(), NOW()
                        FROM budget_entries
                        WHERE trip_id = %s AND tenant_id = %s;
                        """,
                        (new_trip_id, source_canonical_id, tenant_id),
                    )
                    # Create Version 1 Snapshot
                    await db_create_trip_version(
                        tenant_id,
                        new_trip_id,
                        user_id,
                        f"Duplicated from trip {source_canonical_id}",
                        conn=conn,
                        source_kind="duplicate",
                    )
                    # Write trip event & outbox
                    payload_dict = {
                        "trip_id": new_trip_id,
                        "source_trip_id": source_canonical_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": new_cid,
                        "title": new_title,
                        "status": "DRAFT",
                        "created_at": str(row[6]),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.created.v1",
                        "subject": new_cid,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            new_cid,
                            "com.travelbrain.trip.created.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            new_cid,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.created.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    return {
                        "trip_id": new_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "correlation_id": new_cid,
                        "title": new_title,
                        "status": "DRAFT",
                        "lock_version": 1,
                        "created_at": str(row[6]),
                        "updated_at": str(row[7]),
                    }
    # In-memory fallback
    t_dict = {
        "trip_id": new_trip_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "correlation_id": new_cid,
        "active_correlation_id": None,
        "title": new_title,
        "user_query": source_trip.get("user_query", ""),
        "destination": source_trip.get("destination"),
        "departure_city": source_trip.get("departure_city"),
        "start_date": source_trip.get("start_date"),
        "end_date": source_trip.get("end_date"),
        "currency": source_trip.get("currency", "USD"),
        "metadata": meta_dict,
        "status": "DRAFT",
        "lock_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _in_memory_db["trips"][new_trip_id] = t_dict
    return t_dict


async def db_update_trip_metadata(
    tenant_id: str,
    trip_id: str,
    user_id: str,
    patch_dict: dict[str, Any],
    expected_lock_version: int | None = None,
) -> dict[str, Any]:
    """
    Updates trip metadata with lock_version validation, version snapshot,
    trip_event, and outbox record within a single transaction (Section 3.5).
    """
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        """SELECT trip_id, lock_version, status, deleted_at, metadata,
                                  destination, departure_city, start_date, end_date
                           FROM trips
                           WHERE (trip_id = %s OR correlation_id = %s)
                             AND tenant_id = %s FOR UPDATE;""",
                        (trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    real_trip_id, current_lock = row[0], row[1]
                    if row[3] is not None:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    if row[2] in ("PLANNING", "EDITING", "ARCHIVED"):
                        raise TripStateConflictError(
                            f"Trip cannot be edited while in state '{row[2]}'"
                        )
                    expected_lock = (
                        expected_lock_version
                        if expected_lock_version is not None
                        else patch_dict.get("expected_lock_version")
                    )
                    if expected_lock is None:
                        raise ValueError(
                            "expected_lock_version is required for "
                            "trip metadata updates"
                        )
                    if int(expected_lock) != int(current_lock):
                        raise ValueError(
                            f"Lock version conflict: expected {expected_lock}, current is {current_lock}"
                        )
                    updates, vals = [], []
                    existing_metadata = row[4] or {}
                    if isinstance(existing_metadata, str):
                        try:
                            existing_metadata = json.loads(existing_metadata)
                        except (json.JSONDecodeError, TypeError, ValueError):
                            existing_metadata = {}
                    merged_metadata = {
                        **existing_metadata,
                        **(patch_dict.get("metadata") or {}),
                    }
                    stale_domains = dict(merged_metadata.get("stale_domains") or {})
                    current_field_indexes = {
                        "destination": 5,
                        "departure_city": 6,
                        "start_date": 7,
                        "end_date": 8,
                    }
                    changed_fields = {
                        key
                        for key, row_index in current_field_indexes.items()
                        if key in patch_dict and patch_dict.get(key) != row[row_index]
                    }
                    affected_domains: set[str] = set()
                    if "destination" in changed_fields:
                        affected_domains.update(
                            {
                                "flight",
                                "hotel",
                                "weather",
                                "destination",
                                "activities",
                                "transport",
                                "requirements",
                            }
                        )
                    if "departure_city" in changed_fields:
                        affected_domains.update({"flight", "transport"})
                    if {"start_date", "end_date"}.intersection(changed_fields):
                        affected_domains.update(
                            {
                                "flight",
                                "hotel",
                                "weather",
                                "activities",
                                "transport",
                                "requirements",
                            }
                        )
                    metadata_patch = patch_dict.get("metadata") or {}
                    changed_metadata_fields = {
                        key
                        for key, value in metadata_patch.items()
                        if existing_metadata.get(key) != value
                    }
                    if changed_metadata_fields.intersection(
                        {"accommodation", "hotel", "hotel_preferences"}
                    ):
                        affected_domains.add("hotel")
                    if changed_metadata_fields.intersection(
                        {"flight", "flight_preferences", "airline_preferences"}
                    ):
                        affected_domains.add("flight")
                    if affected_domains:
                        stale_at = datetime.now(UTC).isoformat()
                        for domain_name in affected_domains:
                            stale_domains[domain_name] = {
                                "stale": True,
                                "reason": "trip_inputs_changed",
                                "marked_at": stale_at,
                            }
                        merged_metadata["stale_domains"] = stale_domains
                    if "metadata" in patch_dict or affected_domains:
                        updates.append("metadata = %s::jsonb")
                        vals.append(json.dumps(merged_metadata))
                    if "title" in patch_dict and patch_dict["title"] is not None:
                        updates.append("title = %s")
                        vals.append(patch_dict["title"])
                    if "destination" in patch_dict:
                        updates.append("destination = %s")
                        vals.append(patch_dict["destination"])
                    if "departure_city" in patch_dict:
                        updates.append("departure_city = %s")
                        vals.append(patch_dict["departure_city"])
                    if "start_date" in patch_dict:
                        updates.append("start_date = %s")
                        vals.append(patch_dict["start_date"])
                    if "end_date" in patch_dict:
                        updates.append("end_date = %s")
                        vals.append(patch_dict["end_date"])
                    if "currency" in patch_dict and patch_dict["currency"] is not None:
                        updates.append("currency = %s")
                        vals.append(patch_dict["currency"])
                    if updates:
                        updates.append("updated_at = NOW()")
                        updates.append("updated_by = %s")
                        vals.append(user_id)
                        updates.append("lock_version = lock_version + 1")
                        sql = f"UPDATE trips SET {', '.join(updates)} WHERE trip_id = %s AND tenant_id = %s RETURNING trip_id;"
                        vals.extend([real_trip_id, tenant_id])
                        await cur.execute(sql, tuple(vals))
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        "Updated trip metadata",
                        conn=conn,
                        source_kind="manual_edit",
                    )
                    # Write trip event and outbox entry
                    evt_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload_dict = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "patch_dict": patch_dict,
                        "updated_at": datetime.now(UTC).isoformat(),
                    }
                    ce_payload = {
                        "specversion": "1.0",
                        "id": evt_id,
                        "source": "/services/bff-gateway",
                        "type": "com.travelbrain.trip.updated.v1",
                        "subject": real_trip_id,
                        "datacontenttype": "application/json",
                        "data": payload_dict,
                    }
                    await cur.execute(
                        """
                        INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            evt_id,
                            tenant_id,
                            real_trip_id,
                            "com.travelbrain.trip.updated.v1",
                            json.dumps(payload_dict),
                        ),
                    )
                    await cur.execute(
                        """
                        INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload)
                        VALUES (%s, %s, %s, %s, %s::jsonb);
                        """,
                        (
                            tenant_id,
                            real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.updated.v1",
                            json.dumps(ce_payload),
                        ),
                    )
                    res_trip = await get_trip_by_id(real_trip_id, tenant_id=tenant_id)
                    if res_trip is None:
                        raise KeyError(f"Trip '{trip_id}' not found")
                    return res_trip
    raise KeyError(f"Trip '{trip_id}' not found")


async def db_soft_delete_trip(tenant_id: str, trip_id: str, user_id: str) -> bool:
    """Soft-delete a trip with an atomic lifecycle audit and outbox record."""
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE trips SET deleted_at = NOW(), deleted_by = %s, updated_by = %s, updated_at = NOW(), lock_version = lock_version + 1 WHERE (trip_id = %s OR correlation_id = %s) AND tenant_id = %s AND deleted_at IS NULL AND status NOT IN ('PLANNING', 'EDITING') RETURNING trip_id, correlation_id, status;",
                        (user_id, user_id, trip_id, trip_id, tenant_id),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False
                    real_trip_id, cid, prior_status = row
                    await db_create_trip_version(
                        tenant_id,
                        real_trip_id,
                        user_id,
                        f"Soft-deleted trip from status {prior_status}",
                        conn=conn,
                        source_kind="soft_delete",
                    )
                    event_id = f"evt_{uuid.uuid4().hex[:12]}"
                    payload = {
                        "trip_id": real_trip_id,
                        "tenant_id": tenant_id,
                        "actor_user_id": user_id,
                        "status": "DELETED",
                        "previous_status": prior_status,
                    }
                    await cur.execute(
                        "INSERT INTO trip_events (id, tenant_id, correlation_id, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            event_id,
                            tenant_id,
                            cid or real_trip_id,
                            "com.travelbrain.trip.deleted.v1",
                            json.dumps(payload),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO outbox (tenant_id, correlation_id, stream_name, event_type, payload) VALUES (%s, %s, %s, %s, %s::jsonb);",
                        (
                            tenant_id,
                            cid or real_trip_id,
                            "stream:travel:trip:events",
                            "com.travelbrain.trip.deleted.v1",
                            json.dumps(
                                {
                                    "specversion": "1.0",
                                    "id": event_id,
                                    "source": "/services/bff-gateway",
                                    "type": "com.travelbrain.trip.deleted.v1",
                                    "subject": cid or real_trip_id,
                                    "datacontenttype": "application/json",
                                    "data": payload,
                                }
                            ),
                        ),
                    )
                    return True
    for trip in _in_memory_db.get("trips", {}).values():
        if trip.get("tenant_id") == tenant_id and (
            trip.get("trip_id") == trip_id or trip.get("correlation_id") == trip_id
        ):
            if trip.get("deleted_at") is not None or trip.get("status") in (
                "PLANNING",
                "EDITING",
            ):
                return False
            trip["deleted_at"] = datetime.now(UTC).isoformat()
            trip["deleted_by"] = user_id
            trip["lock_version"] = trip.get("lock_version", 0) + 1
            return True
    return False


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
                        "SELECT provenance_id, provider_name, domain, fetch_status, latency_ms, fetched_at FROM provider_provenance WHERE trip_id = %s AND tenant_id = %s ORDER BY fetched_at DESC;",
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
