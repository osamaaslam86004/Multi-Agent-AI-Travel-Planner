"""Phase 4 Durable Workflow Attempt Ledger & Processed Events Migration
Revision ID: 009_phase4_workflow_attempts
Revises: 008_phase4_trip_lifecycle
Create Date: 2026-12-03 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "009_phase4_workflow_attempts"
down_revision: str | None = "008_phase4_trip_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS trip_workflow_attempts (
            attempt_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            trip_id VARCHAR(64) NOT NULL,
            correlation_id VARCHAR(64) NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            workflow_mode VARCHAR(32) NOT NULL DEFAULT 'full',
            status VARCHAR(32) NOT NULL DEFAULT 'QUEUED',
            requested_domains JSONB NOT NULL DEFAULT '[]'::jsonb,
            domain_states JSONB NOT NULL DEFAULT '{}'::jsonb,
            attempt_number INTEGER NOT NULL DEFAULT 1,
            started_at TIMESTAMPTZ,
            deadline_at TIMESTAMPTZ,
            completed_at TIMESTAMPTZ,
            cancelled_at TIMESTAMPTZ,
            last_heartbeat_at TIMESTAMPTZ,
            error_code VARCHAR(64),
            error_message TEXT,
            created_by VARCHAR(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_attempt_tenant_idempotency UNIQUE (tenant_id, idempotency_key),
            CONSTRAINT uq_attempt_tenant_correlation UNIQUE (tenant_id, correlation_id),
            FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_trip_workflow_active
        ON trip_workflow_attempts (tenant_id, status, deadline_at)
        WHERE status IN ('QUEUED', 'RUNNING', 'CANCELLING');
        CREATE INDEX IF NOT EXISTS idx_trip_workflow_trip_created
        ON trip_workflow_attempts (tenant_id, trip_id, created_at DESC);
        ALTER TABLE trip_workflow_attempts ENABLE ROW LEVEL SECURITY;
        ALTER TABLE trip_workflow_attempts FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;
        CREATE POLICY tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts
        FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        -- Table for consumer idempotency tracking (Gap H)
        CREATE TABLE IF NOT EXISTS processed_events (
            event_id VARCHAR(128) NOT NULL,
            tenant_id VARCHAR(64) NOT NULL,
            consumer_group VARCHAR(64) NOT NULL,
            processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (event_id, consumer_group)
        );
        CREATE INDEX IF NOT EXISTS idx_processed_events_tenant ON processed_events (tenant_id, event_id, consumer_group);
        ALTER TABLE processed_events ENABLE ROW LEVEL SECURITY;
        ALTER TABLE processed_events FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;
        CREATE POLICY tenant_isolation_processed_events ON processed_events
        FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        """
    )


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        """
        DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;
        DROP TABLE IF EXISTS processed_events;
        DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;
        DROP INDEX IF EXISTS idx_trip_workflow_trip_created;
        DROP INDEX IF EXISTS idx_trip_workflow_active;
        DROP TABLE IF EXISTS trip_workflow_attempts;
        """
    )
