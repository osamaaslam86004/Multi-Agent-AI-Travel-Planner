"""Phase 3 Core Domain Schema Migration
Revision ID: 003_phase3_core_domain_schema
Revises: 002_phase2_enterprise_identity
Create Date: 2026-11-25 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "003_phase3_core_domain_schema"
down_revision: str | None = "002_phase2_enterprise_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    CREATE TABLE IF NOT EXISTS tenants (
        tenant_id VARCHAR(64) PRIMARY KEY,
        name VARCHAR(255) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    INSERT INTO tenants (tenant_id, name)
    VALUES ('default', 'Default Organization Tenant')
    ON CONFLICT (tenant_id) DO NOTHING;

    CREATE TABLE IF NOT EXISTS users (
        user_id VARCHAR(64) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
        email VARCHAR(255) UNIQUE NOT NULL,
        password_hash TEXT,
        roles TEXT[] DEFAULT '{traveler}',
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS trips (
        trip_id VARCHAR(64) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        user_id VARCHAR(64) NOT NULL,
        correlation_id VARCHAR(128) UNIQUE NOT NULL,
        user_query TEXT NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'GATHERING',
        itinerary TEXT,
        final_response TEXT,
        flight_results TEXT,
        hotel_results TEXT,
        weather_results TEXT,
        flight_degraded BOOLEAN DEFAULT FALSE,
        hotel_degraded BOOLEAN DEFAULT FALSE,
        weather_degraded BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS trip_events (
        id VARCHAR(64) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        correlation_id VARCHAR(128) NOT NULL,
        event_type VARCHAR(128) NOT NULL,
        payload JSONB NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS llm_usage (
        id VARCHAR(64) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        user_id VARCHAR(64) NOT NULL,
        correlation_id VARCHAR(128) NOT NULL,
        provider VARCHAR(64) NOT NULL,
        model VARCHAR(64) NOT NULL,
        prompt_tokens INT NOT NULL DEFAULT 0,
        completion_tokens INT NOT NULL DEFAULT 0,
        total_tokens INT NOT NULL DEFAULT 0,
        latency_ms REAL NOT NULL DEFAULT 0.0,
        cost_estimate REAL DEFAULT 0.0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS outbox (
        id SERIAL PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        correlation_id VARCHAR(128) NOT NULL,
        stream_name VARCHAR(128) NOT NULL,
        event_type VARCHAR(128) NOT NULL,
        payload JSONB NOT NULL,
        processed BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        processed_at TIMESTAMPTZ
    );

    CREATE INDEX IF NOT EXISTS idx_trips_correlation ON trips(correlation_id);
    CREATE INDEX IF NOT EXISTS idx_trips_tenant_user ON trips(tenant_id, user_id);
    CREATE INDEX IF NOT EXISTS idx_trip_events_correlation ON trip_events(correlation_id);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_correlation ON llm_usage(correlation_id);
    CREATE INDEX IF NOT EXISTS idx_outbox_unprocessed ON outbox(processed, created_at) WHERE processed = FALSE;
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP TABLE IF EXISTS outbox CASCADE;
    DROP TABLE IF EXISTS llm_usage CASCADE;
    DROP TABLE IF EXISTS trip_events CASCADE;
    DROP TABLE IF EXISTS trips CASCADE;
    DROP TABLE IF EXISTS users CASCADE;
    DROP TABLE IF EXISTS tenants CASCADE;
    """)
