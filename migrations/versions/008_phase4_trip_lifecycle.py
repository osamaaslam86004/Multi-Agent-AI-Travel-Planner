"""Phase 4 persistent trip lifecycle fields.

Revision ID: 008_phase4_trip_lifecycle
Revises: 007_phase3_ha_performance
Create Date: 2026-12-03 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "008_phase4_trip_lifecycle"
down_revision: str | None = "007_phase3_ha_performance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        """
        ALTER TABLE trips
            ADD COLUMN IF NOT EXISTS planning_attempt_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS active_correlation_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS planning_started_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS planning_completed_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS last_failed_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS archived_from_status VARCHAR(32),
            ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS last_error_code VARCHAR(64),
            ADD COLUMN IF NOT EXISTS last_error_message TEXT,
            ADD COLUMN IF NOT EXISTS lock_version BIGINT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS updated_by VARCHAR(64);

        -- Backfill legacy statuses to Phase 4 authoritative states
        UPDATE trips SET status = 'PLANNING' WHERE status = 'GATHERING';
        UPDATE trips SET status = 'COMPLETED' WHERE status = 'DONE';
        UPDATE trips SET status = 'DRAFT' WHERE status IS NULL OR status = '';

        -- Indexes for Phase 4 state querying
        CREATE INDEX IF NOT EXISTS idx_trips_tenant_status ON trips (tenant_id, status);
        CREATE INDEX IF NOT EXISTS idx_trips_tenant_user_updated ON trips (tenant_id, user_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_trips_tenant_active_corr ON trips (tenant_id, active_correlation_id);
        """
    )


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        """
        DROP INDEX IF EXISTS idx_trips_tenant_active_corr;
        DROP INDEX IF EXISTS idx_trips_tenant_user_updated;
        DROP INDEX IF EXISTS idx_trips_tenant_status;

        ALTER TABLE trips
            DROP COLUMN IF EXISTS updated_by,
            DROP COLUMN IF EXISTS lock_version,
            DROP COLUMN IF EXISTS last_error_message,
            DROP COLUMN IF EXISTS last_error_code,
            DROP COLUMN IF EXISTS deleted_at,
            DROP COLUMN IF EXISTS archived_from_status,
            DROP COLUMN IF EXISTS archived_at,
            DROP COLUMN IF EXISTS cancelled_at,
            DROP COLUMN IF EXISTS last_failed_at,
            DROP COLUMN IF EXISTS planning_completed_at,
            DROP COLUMN IF EXISTS planning_started_at,
            DROP COLUMN IF EXISTS active_correlation_id,
            DROP COLUMN IF EXISTS planning_attempt_count;
        """
    )
