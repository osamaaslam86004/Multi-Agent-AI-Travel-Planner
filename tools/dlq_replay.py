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

import redis.asyncio as aioredis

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
                curr_replay_count = int(event_dict.get("replay_count", 0))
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
            # Extract correlation ID / trip ID
            msg_cid = None
            if isinstance(event_dict, dict):
                msg_cid = event_dict.get("subject") or (
                    event_dict.get("data", {}).get("correlation_id")
                    if isinstance(event_dict.get("data"), dict)
                    else None
                )
            if trip_id and msg_cid != trip_id:
                logger.debug(
                    f"Skipping msg {msg_id}: correlation '{msg_cid}' does not match target '{trip_id}'"
                )
                continue
            # Eligibility check against PostgreSQL (Section 6.8)
            if eligibility_check and msg_cid:
                try:
                    trip = await get_trip_by_id(msg_cid, tenant_id=tenant_id)
                    if trip and trip.get("status") in (
                        "CANCELLED",
                        "ARCHIVED",
                        "DELETED",
                    ):
                        logger.warning(
                            f"Skipping replay for msg {msg_id}: trip '{msg_cid}' is in terminal status '{trip.get('status')}'"
                        )
                        continue
                    attempt = await db_get_workflow_attempt(tenant_id, msg_cid)
                    if attempt and attempt.get("status") in (
                        "CANCELLED",
                        "COMPLETED",
                        "FAILED",
                    ):
                        logger.warning(
                            f"Skipping replay for msg {msg_id}: workflow attempt '{msg_cid}' is in status '{attempt.get('status')}'"
                        )
                        continue
                except (
                    RuntimeError,
                    ValueError,
                    KeyError,
                    TypeError,
                    OSError,
                    AttributeError,
                ) as exc:
                    logger.debug(f"Eligibility lookup exception for {msg_cid}: {exc}")
            if dry_run:
                logger.info(
                    f"[DRY-RUN] Would replay msg {msg_id} -> {orig_stream} (CID: {msg_cid}, attempt: {curr_replay_count + 1})"
                )
                replayed_count += 1
                continue
            # Perform actual replay preserving event ID and adding replay metadata
            new_replay_count = curr_replay_count + 1
            if isinstance(event_dict, dict):
                event_dict["replayed_at"] = datetime.now(UTC).isoformat()
                event_dict["replayed_by"] = f"dlq_replay_operator_{tenant_id}"
                event_dict["replay_count"] = new_replay_count
            ce = (
                CloudEvent[Any](**event_dict)
                if isinstance(event_dict, dict) and "specversion" in event_dict
                else CloudEvent[Any](
                    data=event_dict, source="/services/dlq-replay", type="custom"
                )
            )
            # Record persistent audit event in PostgreSQL
            if msg_cid:
                try:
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
                except (
                    RuntimeError,
                    ValueError,
                    KeyError,
                    TypeError,
                    OSError,
                    AttributeError,
                ) as exc:
                    logger.debug(f"Audit event recording failed for DLQ replay: {exc}")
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
        default="default",
        help="Tenant ID for eligibility checks",
    )
    parser.add_argument(
        "--no-eligibility-check",
        action="store_true",
        help="Bypass PostgreSQL trip status check",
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
