"""Phase 3.6 HA Database Operations & Performance Optimization Migration
Revision ID: 007_phase3_ha_performance
Revises: 006_phase3_data_lifecycle
Create Date: 2026-11-30 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "007_phase3_ha_performance"
down_revision: str | None = "006_phase3_data_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    -- Composite & Partial Performance Indexes for High-Throughput Queries

    -- 1. Optimized trip status lookups by tenant and user
    CREATE INDEX IF NOT EXISTS idx_trips_tenant_user_status
    ON trips(tenant_id, user_id, status);

    -- 2. Fast day-ordered itinerary item retrieval
    CREATE INDEX IF NOT EXISTS idx_itinerary_items_trip_day
    ON itinerary_items(trip_id, day_number, sort_order);

    -- 3. Fast category budget aggregation by trip
    CREATE INDEX IF NOT EXISTS idx_budget_entries_trip
    ON budget_entries(trip_id, category);

    -- 4. Partial index for unread user notifications
    CREATE INDEX IF NOT EXISTS idx_notifications_user_unread
    ON notifications(user_id, is_read)
    WHERE is_read = FALSE;

    -- 5. Fast provider provenance lookup by trip and domain
    CREATE INDEX IF NOT EXISTS idx_provider_provenance_trip
    ON provider_provenance(trip_id, domain);
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP INDEX IF EXISTS idx_provider_provenance_trip;
    DROP INDEX IF EXISTS idx_notifications_user_unread;
    DROP INDEX IF EXISTS idx_budget_entries_trip;
    DROP INDEX IF EXISTS idx_itinerary_items_trip_day;
    DROP INDEX IF EXISTS idx_trips_tenant_user_status;
    """)
