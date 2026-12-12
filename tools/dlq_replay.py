"""DLQ Replay Tool: Admin CLI utility for inspecting and replaying failed messages
from the Dead Letter Queue ('stream:travel:dlq') back to their original target streams (Gap G / Section 6.8).
Supports tenant/trip filtering, dry-run inspection, bounded replay caps, and database eligibility checks.
"""

import argparse
import asyncio
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
from services.common.db import (
    db_get_workflow_attempt,
    get_trip_by_id,
    record_trip_event,
)
from services.common.schemas import CloudEvent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("dlq_replay")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")
DLQ_STREAM = "stream:travel:dlq"
DLQ_TERMINAL_STREAM = "stream:travel:dlq:terminal"


async def replay_dlq(
    limit: int = 100,
    dry_run: bool = False,
    trip_id: str | None = None,
    tenant_id: str = "default",
    eligibility_check: bool = True,
    max_replays: int = 3,
) -> int:
    """Replays messages from DLQ back to their original stream with filtering, hard replay caps, and eligibility validation (Section 6.8)."""
    if not tenant_id or not tenant_id.strip():
        raise ValueError("A non-empty tenant_id is required for DLQ replay")
    if limit < 1 or limit > 1000 or max_replays < 1 or max_replays > 10:
        raise ValueError(
            "DLQ replay bounds must be limit 1..1000 and max_replays 1..10"
        )
    r = aioredis.from_url(
        REDIS_URL, password=REDIS_PASSWORD or None, decode_responses=True
    )
    try:
        await r.ping()
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        logger.error(f"Failed to connect to Redis at {REDIS_URL}: {exc}")
        return 0
    messages = await r.xrange(DLQ_STREAM, count=limit)
    if not messages:
        logger.info("No messages found in DLQ.")
        await r.close()
        return 0
    logger.info(
        f"Found {len(messages)} messages in DLQ stream '{DLQ_STREAM}' "
        f"(dry_run={dry_run}, trip_filter={trip_id}, max_replays={max_replays}). Starting scan..."
    )
    replayed_count = 0
    for msg_id, data in messages:
        orig_stream = data.get("original_stream")
        raw_event_data = data.get("event") or data.get("data")
        if not orig_stream or not raw_event_data:
            logger.warning(f"Skipping malformed DLQ message {msg_id}")
            continue
        try:
            event_dict = (
                json.loads(raw_event_data)
                if isinstance(raw_event_data, str)
                else raw_event_data
            )
            # Extract replay count
            curr_replay_count = 0
            if isinstance(event_dict, dict):
                prior_data = event_dict.get("data", {})
                replay_meta = (
                    prior_data.get("_dlq_replay", {})
                    if isinstance(prior_data, dict)
                    else {}
                )
                curr_replay_count = int(
                    replay_meta.get("replay_count", event_dict.get("replay_count", 0))
                )
            # Enforce hard replay cap
            if curr_replay_count >= max_replays:
                logger.warning(
                    f"Message {msg_id} reached hard replay cap ({curr_replay_count} >= {max_replays}); "
                    f"forwarding to terminal stream '{DLQ_TERMINAL_STREAM}'."
                )
                if not dry_run:
                    term_payload = {
                        "original_msg_id": msg_id,
                        "original_stream": orig_stream,
                        "replay_count": curr_replay_count,
                        "terminal_at": datetime.now(UTC).isoformat(),
                        "event": json.dumps(event_dict)
                        if isinstance(event_dict, dict)
                        else str(event_dict),
                    }
                    await r.xadd(
                        DLQ_TERMINAL_STREAM,
                        term_payload,
                        maxlen=10000,
                        approximate=True,
                    )
                    await r.xdel(DLQ_STREAM, msg_id)
                continue
            # Extract and validate immutable event identity before considering replay.
            msg_data = (
                event_dict.get("data", {}) if isinstance(event_dict, dict) else {}
            )
            msg_cid = (
                event_dict.get("subject") if isinstance(event_dict, dict) else None
            )
            msg_cid = msg_cid or (
                msg_data.get("correlation_id") if isinstance(msg_data, dict) else None
            )
            event_tenant = (
                msg_data.get("tenant_id") if isinstance(msg_data, dict) else None
            )
            event_trip_id = (
                msg_data.get("trip_id") if isinstance(msg_data, dict) else None
            )
            if not event_tenant or str(event_tenant) != tenant_id:
                logger.warning(
                    "Skipping DLQ message %s: tenant identity missing or mismatched",
                    msg_id,
                )
                continue
            if trip_id and trip_id not in (msg_cid, event_trip_id):
                logger.debug(
                    f"Skipping msg {msg_id}: correlation '{msg_cid}' does not match target '{trip_id}'"
                )
                continue
            # PostgreSQL is authoritative: replay only the currently active workflow.
            if not msg_cid or not event_trip_id:
                logger.warning(
                    "Skipping DLQ message %s: durable trip/workflow identity missing",
                    msg_id,
                )
                continue
            if eligibility_check:
                trip = await get_trip_by_id(
                    str(event_trip_id), tenant_id=tenant_id, replica=False
                )
                if not trip or trip.get("deleted_at") is not None:
                    logger.warning(
                        "Skipping DLQ message %s: trip is missing or deleted", msg_id
                    )
                    continue
                if trip.get("active_correlation_id") != msg_cid or trip.get(
                    "status"
                ) not in ("PLANNING", "EDITING"):
                    logger.warning(
                        "Skipping DLQ message %s: workflow is no longer active", msg_id
                    )
                    continue
                attempt = await db_get_workflow_attempt(tenant_id, msg_cid)
                if (
                    not attempt
                    or attempt.get("trip_id") != event_trip_id
                    or attempt.get("status") not in ("QUEUED", "RUNNING")
                ):
                    logger.warning(
                        "Skipping DLQ message %s: workflow attempt is not replay-eligible",
                        msg_id,
                    )
                    continue
            else:
                raise ValueError("DLQ replay eligibility checks cannot be disabled")
            if dry_run:
                logger.info(
                    f"[DRY-RUN] Would replay msg {msg_id} -> {orig_stream} (CID: {msg_cid}, attempt: {curr_replay_count + 1})"
                )
                replayed_count += 1
                continue
            # Perform actual replay preserving event ID and adding replay metadata
            new_replay_count = curr_replay_count + 1
            if isinstance(event_dict, dict):
                event_data = event_dict.setdefault("data", {})
                if not isinstance(event_data, dict):
                    event_data = {"payload": event_data}
                    event_dict["data"] = event_data
                event_data["_dlq_replay"] = {
                    "replayed_at": datetime.now(UTC).isoformat(),
                    "replayed_by": f"dlq_replay_operator_{tenant_id}",
                    "replay_count": new_replay_count,
                }
            ce = (
                CloudEvent[Any](**event_dict)
                if isinstance(event_dict, dict) and "specversion" in event_dict
                else CloudEvent[Any](
                    data=event_dict, source="/services/dlq-replay", type="custom"
                )
            )
            # Record persistent audit event in PostgreSQL
            if msg_cid:
                await record_trip_event(
                    tenant_id=tenant_id,
                    correlation_id=msg_cid,
                    event_type="com.travelbrain.dlq.replayed.v1",
                    payload={
                        "dlq_msg_id": msg_id,
                        "original_stream": orig_stream,
                        "replay_count": new_replay_count,
                        "replayed_at": datetime.now(UTC).isoformat(),
                    },
                )
            payload = ce.model_dump()
            await r.xadd(
                orig_stream,
                {"event": json.dumps(payload)},
                maxlen=10000,
                approximate=True,
            )
            await r.xdel(DLQ_STREAM, msg_id)
            replayed_count += 1
            logger.info(
                f"Replayed message {msg_id} -> {orig_stream} (Event: {ce.type}, Replay count: {new_replay_count})"
            )
        except (
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            AttributeError,
            json.JSONDecodeError,
        ) as exc:
            logger.error(f"Failed replaying message {msg_id}: {exc}")
    await r.close()
    logger.info(f"DLQ Replay finish: {replayed_count} messages processed.")
    return replayed_count


def main() -> None:
    parser = argparse.ArgumentParser(
        description="TravelBrain AI Dead Letter Queue (DLQ) Replay Utility"
    )
    parser.add_argument(
        "--limit", type=int, default=100, help="Max messages to scan from DLQ"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect messages without publishing or deleting",
    )
    parser.add_argument(
        "--trip-id",
        type=str,
        default=None,
        help="Filter replay by specific trip_id or correlation_id",
    )
    parser.add_argument(
        "--tenant-id",
        type=str,
        required=True,
        help="Tenant ID for eligibility checks",
    )
    parser.add_argument(
        "--no-eligibility-check",
        action="store_true",
        help="Deprecated; eligibility checks cannot be bypassed",
    )
    parser.add_argument(
        "--max-replays",
        type=int,
        default=3,
        help="Hard cap on max replay attempts per message before terminal DLQ routing",
    )
    args = parser.parse_args()
    asyncio.run(
        replay_dlq(
            limit=args.limit,
            dry_run=args.dry_run,
            trip_id=args.trip_id,
            tenant_id=args.tenant_id,
            eligibility_check=not args.no_eligibility_check,
            max_replays=args.max_replays,
        )
    )


if __name__ == "__main__":
    main()
