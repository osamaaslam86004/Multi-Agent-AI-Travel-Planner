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
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_trips_tenant_user_status ON trips(tenant_id, user_id, status);"
        )
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_trips_tenant_user;")
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_itinerary_items_trip_day ON itinerary_items(trip_id, day_number, sort_order);"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_budget_entries_trip ON budget_entries(trip_id, category);"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_notifications_user_unread ON notifications(user_id, is_read) WHERE is_read = FALSE;"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_provider_provenance_trip ON provider_provenance(trip_id, domain);"
        )


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_provider_provenance_trip;")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_notifications_user_unread;")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_budget_entries_trip;")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_itinerary_items_trip_day;")
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_trips_tenant_user ON trips(tenant_id, user_id);"
        )
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_trips_tenant_user_status;")
