"""Phase 3 Data Lifecycle, Archival & Retention Migration
Revision ID: 006_phase3_data_lifecycle
Revises: 005_phase3_rls_policies
Create Date: 2026-11-30 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "006_phase3_data_lifecycle"
down_revision: str | None = "005_phase3_rls_policies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    -- Add archived_at timestamp column to trips
    ALTER TABLE trips ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

    -- Performance indexes for retention, purge, and archival queries
    CREATE INDEX IF NOT EXISTS idx_outbox_processed_at ON outbox(processed, processed_at) WHERE processed = TRUE;
    CREATE INDEX IF NOT EXISTS idx_trip_events_created_at ON trip_events(created_at);
    CREATE INDEX IF NOT EXISTS idx_trips_status_updated_at ON trips(status, updated_at);
    CREATE INDEX IF NOT EXISTS idx_user_profiles_pending_deletion ON user_profiles(status, deletion_scheduled_at) WHERE status = 'pending_deletion';
    CREATE INDEX IF NOT EXISTS idx_active_sessions_expires_at ON active_sessions(expires_at);
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP INDEX IF EXISTS idx_active_sessions_expires_at;
    DROP INDEX IF EXISTS idx_user_profiles_pending_deletion;
    DROP INDEX IF EXISTS idx_trips_status_updated_at;
    DROP INDEX IF EXISTS idx_trip_events_created_at;
    DROP INDEX IF EXISTS idx_outbox_processed_at;
    ALTER TABLE trips DROP COLUMN IF EXISTS archived_at;
    """)
