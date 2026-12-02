"""
Operational Data Migration and Transformation CLI Tool.
Handles backfilling missing tenant_id values across legacy tables and
parsing raw trip itinerary text/markdown into structured itinerary_items.
"""

import argparse
import asyncio
import hashlib
import logging
import re
from typing import Any

from services.common.db import close_db_pool, init_admin_pool

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("tools.migrate_domain_data")


async def backfill_tenant_ids(
    pool: Any, default_tenant: str = "default", dry_run: bool = False
) -> dict[str, int]:
    tables = ["user_profiles", "trips", "trip_events", "llm_usage", "outbox"]
    stats = {}
    async with pool.connection() as conn, conn.cursor() as cur:
        # Ensure default tenant exists
        await cur.execute(
            "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s) ON CONFLICT (tenant_id) DO NOTHING;",
            (default_tenant, "Default Organization Tenant"),
        )
        for table in tables:
            query = f"SELECT COUNT(*) FROM {table} WHERE tenant_id IS NULL OR tenant_id = '';"
            await cur.execute(query)
            count = (await cur.fetchone())[0]
            stats[table] = count
            logger.info(f"Table '{table}': {count} records require tenant_id backfill.")
            if not dry_run and count > 0:
                update_sql = f"UPDATE {table} SET tenant_id = %s WHERE tenant_id IS NULL OR tenant_id = '';"
                await cur.execute(update_sql, (default_tenant,))
                logger.info(
                    f"Updated {count} records in '{table}' with tenant_id='{default_tenant}'."
                )
        if not dry_run:
            await conn.commit()
    return stats


def parse_itinerary_text(raw_text: str) -> list[dict[str, Any]]:
    if not raw_text or not raw_text.strip():
        return []
    items = []
    current_day = 1
    sort_order = 1
    lines = raw_text.splitlines()
    day_regex = re.compile(r"^(?:[#*\s]+)?Day\s+(\d+)\b", re.IGNORECASE)
    for line in lines:
        line_str = line.strip()
        if not line_str:
            continue
        day_match = day_regex.match(line_str)
        if day_match:
            current_day = int(day_match.group(1))
            sort_order = 1
            continue
        # Check for activity bullet point or title
        if line_str.startswith(("-", "*", "•", "1.", "2.", "3.", "4.", "5.")):
            clean_title = re.sub(r"^[-*•\d\.\s]+", "", line_str).strip()
            if not clean_title:
                continue
            category = "activity"
            title_lower = clean_title.lower()
            if (
                "flight" in title_lower
                or "fly" in title_lower
                or "airport" in title_lower
            ):
                category = "flight"
            elif (
                "hotel" in title_lower
                or "stay" in title_lower
                or "check-in" in title_lower
                or "resort" in title_lower
            ):
                category = "hotel"
            elif (
                "dinner" in title_lower
                or "lunch" in title_lower
                or "breakfast" in title_lower
                or "restaurant" in title_lower
            ):
                category = "meal"
            elif (
                "train" in title_lower
                or "bus" in title_lower
                or "transit" in title_lower
                or "drive" in title_lower
            ):
                category = "transit"
            items.append(
                {
                    "day_number": current_day,
                    "sort_order": sort_order,
                    "title": clean_title[:255],
                    "description": clean_title,
                    "category": category,
                }
            )
            sort_order += 1
    return items


async def transform_itineraries_to_structured_items(
    pool: Any, dry_run: bool = False
) -> int:
    created_count = 0
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT trip_id, tenant_id, itinerary, final_response FROM trips WHERE itinerary IS NOT NULL OR final_response IS NOT NULL;"
        )
        rows = await cur.fetchall()
        logger.info(
            f"Found {len(rows)} trips to evaluate for itinerary item transformation."
        )
        for row in rows:
            trip_id, tenant_id, itinerary_text, final_resp = (
                row[0],
                row[1] or "default",
                row[2],
                row[3],
            )
            raw = itinerary_text or final_resp or ""
            parsed_items = parse_itinerary_text(raw)
            if not parsed_items:
                continue
            for item in parsed_items:
                det_digest = hashlib.sha256(
                    f"{trip_id}:{item['day_number']}:{item['sort_order']}:{item['title']}".encode()
                ).hexdigest()[:16]
                det_item_id = f"item_{det_digest}"
                if not dry_run:
                    await cur.execute(
                        """
                        INSERT INTO itinerary_items (item_id, trip_id, tenant_id, day_number, sort_order, title, description, category)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (item_id) DO NOTHING;
                        """,
                        (
                            det_item_id,
                            trip_id,
                            tenant_id,
                            item["day_number"],
                            item["sort_order"],
                            item["title"],
                            item["description"],
                            item["category"],
                        ),
                    )
                created_count += 1
        if not dry_run:
            await conn.commit()
    logger.info(
        f"Parsed and created {created_count} structured itinerary items (dry_run={dry_run})."
    )
    return created_count


async def run_data_migration(default_tenant: str = "default", dry_run: bool = False):
    logger.info(f"Starting Phase 3.2 data migration CLI (dry_run={dry_run})...")
    pool = await init_admin_pool()
    if pool is None:
        logger.warning(
            "Postgres pool unavailable. Development/memory mode active - skipping DB transformations."
        )
        return
    try:
        await backfill_tenant_ids(pool, default_tenant=default_tenant, dry_run=dry_run)
        await transform_itineraries_to_structured_items(pool, dry_run=dry_run)
        logger.info("Phase 3.2 data migration completed successfully.")
    except Exception:
        logger.exception("Data migration failed")
        raise
    finally:
        await close_db_pool()


def main():
    parser = argparse.ArgumentParser(
        description="TravelBrain AI Domain Data Migration CLI"
    )
    parser.add_argument(
        "--default-tenant",
        default="default",
        help="Default tenant ID for legacy records",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Perform a dry run without committing changes",
    )
    args = parser.parse_args()
    asyncio.run(
        run_data_migration(default_tenant=args.default_tenant, dry_run=args.dry_run)
    )


if __name__ == "__main__":
    main()
