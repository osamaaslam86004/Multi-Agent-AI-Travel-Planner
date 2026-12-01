#!/usr/bin/env python3
"""
Automated Maintenance & Data Retention Cleanup Tool.
Executes database purges for expired outbox events, transient trip audit records,
archives completed trips older than retention policy, scavenges soft-deleted user accounts past grace period,
and audits/enforces mandatory TTLs on transient Redis keys.
"""

import argparse
import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from services.common.db import (
    db_archive_expired_trips,
    db_purge_expired_outbox,
    db_purge_expired_trip_events,
    db_purge_hard_deleted_accounts,
    init_db_pool,
)
from services.shared.redis_client import get_redis_client

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tools.cleanup_expired_data")
# Recommended TTL policies (in seconds) for transient Redis keys
REDIS_TTL_RULES = [
    ("session:*", 86400),  # 24 hours
    ("barrier:*", 3600),  # 1 hour
    ("trip:events:*", 86400),  # 24 hours
    ("rate_limit:*", 3600),  # 1 hour
    ("rl:*", 3600),  # 1 hour
    ("flight:cache:*", 604800),  # 7 days
    ("hotel:cache:*", 604800),  # 7 days
    ("weather:cache:*", 604800),  # 7 days
]


async def audit_and_enforce_redis_ttls(
    redis_client: Any, dry_run: bool = False
) -> dict[str, int]:
    """
    Audits transient Redis keys to ensure mandatory expiration TTLs are set.
    Keys without expiration (TTL == -1) receive default policy TTLs.
    """
    results = {"keys_scanned": 0, "keys_updated": 0, "dry_run_keys": 0}
    if not redis_client:
        logger.warning("Redis client unavailable; skipping Redis TTL audit.")
        return results
    try:
        for pattern, default_ttl in REDIS_TTL_RULES:
            cursor = 0
            while True:
                cursor, keys = await redis_client.scan(
                    cursor=cursor, match=pattern, count=100
                )
                for k in keys:
                    results["keys_scanned"] += 1
                    ttl = await redis_client.ttl(k)
                    if ttl == -1:  # Key exists with no TTL
                        if dry_run:
                            results["dry_run_keys"] += 1
                            logger.info(
                                f"[DRY-RUN] Would set TTL {default_ttl}s on key '{k}'"
                            )
                        else:
                            await redis_client.expire(k, default_ttl)
                            results["keys_updated"] += 1
                            logger.debug(
                                f"Enforced TTL {default_ttl}s on unexpiring key '{k}'"
                            )
                if cursor == 0:
                    break
    except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError) as exc:
        logger.warning(f"Error during Redis TTL audit scan: {exc}")
    return results


async def run_data_cleanup(
    outbox_days: int = 7,
    event_days: int = 90,
    trip_years: int = 2,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Main asynchronous retention and cleanup routine.
    """
    timestamp = datetime.now(UTC).isoformat()
    logger.info(
        f"Starting data cleanup run at {timestamp} "
        f"(outbox_days={outbox_days}, event_days={event_days}, trip_years={trip_years}, dry_run={dry_run})..."
    )
    metrics = {
        "timestamp": timestamp,
        "dry_run": dry_run,
        "outbox_purged": 0,
        "events_purged": 0,
        "trips_archived": 0,
        "accounts_scavenged": 0,
        "redis_metrics": {"keys_scanned": 0, "keys_updated": 0},
    }
    if dry_run:
        logger.info("[DRY-RUN] Simulating data retention and cleanup policies...")
        await init_db_pool()
        try:
            metrics["outbox_purged"] = await db_purge_expired_outbox(
                days=outbox_days, dry_run=True
            )
            metrics["events_purged"] = await db_purge_expired_trip_events(
                days=event_days, dry_run=True
            )
            metrics["trips_archived"] = await db_archive_expired_trips(
                active_years=trip_years, dry_run=True
            )
            metrics["accounts_scavenged"] = await db_purge_hard_deleted_accounts(
                dry_run=True
            )
        except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError) as exc:
            logger.error(f"[DRY-RUN] Database retention count estimation error: {exc}")
        r_client = await get_redis_client()
        metrics["redis_metrics"] = await audit_and_enforce_redis_ttls(
            r_client, dry_run=True
        )
        return metrics
    # 1. Initialize DB pool
    await init_db_pool()
    # 2. Execute DB purge & archival policies
    try:
        metrics["outbox_purged"] = await db_purge_expired_outbox(days=outbox_days)
        logger.info(
            f"Purged {metrics['outbox_purged']} processed outbox records older than {outbox_days} days."
        )
        metrics["events_purged"] = await db_purge_expired_trip_events(days=event_days)
        logger.info(
            f"Purged {metrics['events_purged']} transient trip events older than {event_days} days."
        )
        metrics["trips_archived"] = await db_archive_expired_trips(
            active_years=trip_years
        )
        logger.info(
            f"Archived {metrics['trips_archived']} completed trips older than {trip_years} years."
        )
        metrics["accounts_scavenged"] = await db_purge_hard_deleted_accounts()
        logger.info(
            f"Scavenged & anonymized {metrics['accounts_scavenged']} soft-deleted accounts past grace period."
        )
    except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError) as exc:
        logger.error(f"Database retention cleanup error: {exc}")
    # 3. Redis TTL audit & enforcement
    r_client = await get_redis_client()
    metrics["redis_metrics"] = await audit_and_enforce_redis_ttls(
        r_client, dry_run=False
    )
    logger.info("Data cleanup and retention run completed successfully.")
    return metrics


def main():
    parser = argparse.ArgumentParser(
        description="Automated Maintenance & Data Retention Cleanup Tool for TravelBrain AI"
    )
    parser.add_argument(
        "--outbox-days",
        type=int,
        default=7,
        help="Outbox retention threshold in days (default: 7)",
    )
    parser.add_argument(
        "--event-days",
        type=int,
        default=90,
        help="Trip events audit retention threshold in days (default: 90)",
    )
    parser.add_argument(
        "--trip-years",
        type=int,
        default=2,
        help="Trip active status retention threshold in years (default: 2)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate cleanup operations without executing destructive writes",
    )
    args = parser.parse_args()
    metrics = asyncio.run(
        run_data_cleanup(
            outbox_days=args.outbox_days,
            event_days=args.event_days,
            trip_years=args.trip_years,
            dry_run=args.dry_run,
        )
    )
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
