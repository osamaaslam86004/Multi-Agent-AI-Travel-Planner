"""Consolidated Phase 4 trip lifecycle and workflow management schema.
Fresh-database baseline. Replaces original Phase 4 revisions 008-010.
"""

from alembic import op

revision = "004_trip_lifecycle_workflow_management"
down_revision = "003_database_persistence_and_data_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        "\n        ALTER TABLE trips\n            ADD COLUMN IF NOT EXISTS title VARCHAR(255),\n            ADD COLUMN IF NOT EXISTS destination VARCHAR(255),\n            ADD COLUMN IF NOT EXISTS departure_city VARCHAR(255),\n            ADD COLUMN IF NOT EXISTS start_date VARCHAR(64),\n            ADD COLUMN IF NOT EXISTS end_date VARCHAR(64),\n            ADD COLUMN IF NOT EXISTS currency VARCHAR(10) DEFAULT 'USD',\n            ADD COLUMN IF NOT EXISTS metadata JSONB DEFAULT '{}'::jsonb,\n            ADD COLUMN IF NOT EXISTS planning_attempt_count INTEGER NOT NULL DEFAULT 0,\n            ADD COLUMN IF NOT EXISTS active_correlation_id VARCHAR(64),\n            ADD COLUMN IF NOT EXISTS planning_started_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS planning_completed_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS last_failed_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS archived_from_status VARCHAR(32),\n            ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,\n            ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(64),\n            ADD COLUMN IF NOT EXISTS last_error_code VARCHAR(64),\n            ADD COLUMN IF NOT EXISTS last_error_message TEXT,\n            ADD COLUMN IF NOT EXISTS lock_version BIGINT NOT NULL DEFAULT 0,\n            ADD COLUMN IF NOT EXISTS updated_by VARCHAR(64);\n        -- Backfill legacy statuses to Phase 4 authoritative states\n        UPDATE trips SET status = 'PLANNING' WHERE status = 'GATHERING';\n        UPDATE trips SET status = 'COMPLETED' WHERE status = 'DONE';\n        UPDATE trips SET status = 'DRAFT' WHERE status IS NULL OR status = '';\n        ALTER TABLE trips ALTER COLUMN status SET DEFAULT 'DRAFT';\n        ALTER TABLE trips DROP CONSTRAINT IF EXISTS ck_trips_phase4_status;\n        ALTER TABLE trips ADD CONSTRAINT ck_trips_phase4_status\n            CHECK (status IN ('DRAFT', 'PLANNING', 'PARTIAL', 'COMPLETED',\n                              'EDITING', 'FAILED', 'CANCELLED', 'ARCHIVED'));\n        -- Indexes for Phase 4 state querying\n        CREATE INDEX IF NOT EXISTS idx_trips_tenant_status ON trips (tenant_id, status);\n        CREATE INDEX IF NOT EXISTS idx_trips_tenant_user_updated ON trips (tenant_id, user_id, updated_at DESC);\n        CREATE INDEX IF NOT EXISTS idx_trips_tenant_active_corr ON trips (tenant_id, active_correlation_id);\n        "
    )
    op.execute(
        "\n        CREATE TABLE IF NOT EXISTS trip_workflow_attempts (\n            attempt_id VARCHAR(64) PRIMARY KEY,\n            tenant_id VARCHAR(64) NOT NULL,\n            trip_id VARCHAR(64) NOT NULL,\n            correlation_id VARCHAR(64) NOT NULL,\n            idempotency_key VARCHAR(128) NOT NULL,\n            workflow_mode VARCHAR(32) NOT NULL DEFAULT 'full',\n            status VARCHAR(32) NOT NULL DEFAULT 'QUEUED',\n            requested_domains JSONB NOT NULL DEFAULT '[]'::jsonb,\n            domain_states JSONB NOT NULL DEFAULT '{}'::jsonb,\n            attempt_number INTEGER NOT NULL DEFAULT 1,\n            started_at TIMESTAMPTZ,\n            deadline_at TIMESTAMPTZ,\n            completed_at TIMESTAMPTZ,\n            cancelled_at TIMESTAMPTZ,\n            last_heartbeat_at TIMESTAMPTZ,\n            error_code VARCHAR(64),\n            error_message TEXT,\n            created_by VARCHAR(64) NOT NULL,\n            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),\n            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),\n            CONSTRAINT uq_attempt_tenant_idempotency UNIQUE (tenant_id, idempotency_key),\n            CONSTRAINT uq_attempt_tenant_correlation UNIQUE (tenant_id, correlation_id),\n            FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n        );\n        CREATE INDEX IF NOT EXISTS idx_trip_workflow_active\n        ON trip_workflow_attempts (tenant_id, status, deadline_at)\n        WHERE status IN ('QUEUED', 'RUNNING', 'CANCELLING');\n        CREATE INDEX IF NOT EXISTS idx_trip_workflow_trip_created\n        ON trip_workflow_attempts (tenant_id, trip_id, created_at DESC);\n        ALTER TABLE trip_workflow_attempts ENABLE ROW LEVEL SECURITY;\n        ALTER TABLE trip_workflow_attempts FORCE ROW LEVEL SECURITY;\n        DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;\n        CREATE POLICY tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts\n        FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))\n        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));\n        -- Table for consumer idempotency tracking (Gap H)\n        CREATE TABLE IF NOT EXISTS processed_events (\n            event_id VARCHAR(128) NOT NULL,\n            tenant_id VARCHAR(64) NOT NULL,\n            consumer_group VARCHAR(64) NOT NULL,\n            processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),\n            PRIMARY KEY (event_id, consumer_group)\n        );\n        CREATE INDEX IF NOT EXISTS idx_processed_events_tenant ON processed_events (tenant_id, event_id, consumer_group);\n        ALTER TABLE processed_events ENABLE ROW LEVEL SECURITY;\n        ALTER TABLE processed_events FORCE ROW LEVEL SECURITY;\n        DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;\n        CREATE POLICY tenant_isolation_processed_events ON processed_events\n        FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))\n        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));\n        "
    )
    op.execute("ALTER TABLE trip_workflow_attempts ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE trip_workflow_attempts FORCE ROW LEVEL SECURITY;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;"
    )
    op.execute(
        "\n        CREATE POLICY tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts\n        FOR ALL\n        USING (tenant_id = current_setting('app.current_tenant_id', false))\n        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));\n    "
    )
    op.execute("ALTER TABLE processed_events ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE processed_events FORCE ROW LEVEL SECURITY;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;"
    )
    op.execute(
        "\n        CREATE POLICY tenant_isolation_processed_events ON processed_events\n        FOR ALL\n        USING (tenant_id = current_setting('app.current_tenant_id', false))\n        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));\n    "
    )
    op.execute(
        "ALTER TABLE processed_events DROP CONSTRAINT IF EXISTS processed_events_pkey;"
    )
    op.execute(
        "ALTER TABLE processed_events ADD CONSTRAINT processed_events_pkey PRIMARY KEY (tenant_id, event_id, consumer_group);"
    )


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        "ALTER TABLE processed_events DROP CONSTRAINT IF EXISTS processed_events_pkey;"
    )
    op.execute(
        "ALTER TABLE processed_events ADD CONSTRAINT processed_events_pkey PRIMARY KEY (event_id, consumer_group);"
    )
    op.execute("ALTER TABLE trips DROP CONSTRAINT IF EXISTS ck_trips_phase4_status;")
    op.execute("ALTER TABLE trips ALTER COLUMN status SET DEFAULT 'GATHERING';")
    op.execute(
        "\n        DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;\n        DROP TABLE IF EXISTS processed_events;\n        DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;\n        DROP INDEX IF EXISTS idx_trip_workflow_trip_created;\n        DROP INDEX IF EXISTS idx_trip_workflow_active;\n        DROP TABLE IF EXISTS trip_workflow_attempts;\n        "
    )
    op.execute(
        "\n        DROP INDEX IF EXISTS idx_trips_tenant_active_corr;\n        DROP INDEX IF EXISTS idx_trips_tenant_user_updated;\n        DROP INDEX IF EXISTS idx_trips_tenant_status;\n        ALTER TABLE trips\n            DROP COLUMN IF EXISTS updated_by,\n            DROP COLUMN IF EXISTS lock_version,\n            DROP COLUMN IF EXISTS last_error_message,\n            DROP COLUMN IF EXISTS last_error_code,\n            DROP COLUMN IF EXISTS deleted_by,\n            DROP COLUMN IF EXISTS deleted_at,\n            DROP COLUMN IF EXISTS archived_from_status,\n            DROP COLUMN IF EXISTS archived_at,\n            DROP COLUMN IF EXISTS cancelled_at,\n            DROP COLUMN IF EXISTS last_failed_at,\n            DROP COLUMN IF EXISTS planning_completed_at,\n            DROP COLUMN IF EXISTS planning_started_at,\n            DROP COLUMN IF EXISTS active_correlation_id,\n            DROP COLUMN IF EXISTS planning_attempt_count,\n            DROP COLUMN IF EXISTS metadata,\n            DROP COLUMN IF EXISTS currency,\n            DROP COLUMN IF EXISTS end_date,\n            DROP COLUMN IF EXISTS start_date,\n            DROP COLUMN IF EXISTS departure_city,\n            DROP COLUMN IF EXISTS destination,\n            DROP COLUMN IF EXISTS title;\n        "
    )
