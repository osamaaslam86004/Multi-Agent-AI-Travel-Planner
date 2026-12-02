"""Phase 3 Domain Expansion Schema Migration
Revision ID: 004_phase3_domain_expansion
Revises: 003_phase3_core_domain_schema
Create Date: 2026-11-26 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "004_phase3_domain_expansion"
down_revision: str | None = "003_phase3_core_domain_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    -- User Preferences
    CREATE TABLE IF NOT EXISTS user_preferences (
        preference_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        preferred_currency VARCHAR(10) DEFAULT 'USD',
        preferred_pace VARCHAR(32) DEFAULT 'moderate',
        budget_tier VARCHAR(32) DEFAULT 'mid_range',
        dietary_restrictions JSONB DEFAULT '[]'::jsonb,
        preferred_airlines JSONB DEFAULT '[]'::jsonb,
        preferred_hotel_chains JSONB DEFAULT '[]'::jsonb,
        accessibility_needs JSONB DEFAULT '[]'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        UNIQUE(user_id)
    );

    -- Trip Versions
    CREATE TABLE IF NOT EXISTS trip_versions (
        version_id VARCHAR(64) PRIMARY KEY,
        trip_id VARCHAR(64) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        version_number INT NOT NULL,
        snapshot_payload JSONB NOT NULL,
        change_summary TEXT,
        created_by VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        UNIQUE(trip_id, version_number),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );

    -- Trip Collaborators
    CREATE TABLE IF NOT EXISTS trip_collaborators (
        trip_id VARCHAR(64) NOT NULL,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        role VARCHAR(32) NOT NULL DEFAULT 'viewer',
        invited_by VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        PRIMARY KEY (trip_id, user_id),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );

    -- Itinerary Items
    CREATE TABLE IF NOT EXISTS itinerary_items (
        item_id VARCHAR(64) PRIMARY KEY,
        trip_id VARCHAR(64) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        day_number INT NOT NULL,
        sort_order INT NOT NULL,
        title VARCHAR(255) NOT NULL,
        description TEXT,
        category VARCHAR(64) NOT NULL,
        start_time TIMESTAMPTZ,
        end_time TIMESTAMPTZ,
        location_name VARCHAR(255),
        latitude DOUBLE PRECISION,
        longitude DOUBLE PRECISION,
        estimated_cost NUMERIC(12, 2) DEFAULT 0.00,
        currency VARCHAR(10) DEFAULT 'USD',
        booking_reference VARCHAR(128),
        metadata JSONB DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );

    -- Budget Entries
    CREATE TABLE IF NOT EXISTS budget_entries (
        entry_id VARCHAR(64) PRIMARY KEY,
        trip_id VARCHAR(64) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        category VARCHAR(64) NOT NULL,
        allocated_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
        actual_amount NUMERIC(12, 2) DEFAULT 0.00,
        currency VARCHAR(10) DEFAULT 'USD',
        notes TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );

    -- Saved Items
    CREATE TABLE IF NOT EXISTS saved_items (
        saved_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        item_type VARCHAR(64) NOT NULL,
        title VARCHAR(255) NOT NULL,
        payload JSONB NOT NULL,
        tags JSONB DEFAULT '[]'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    -- Travel Documents
    CREATE TABLE IF NOT EXISTS travel_documents (
        doc_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        trip_id VARCHAR(64) REFERENCES trips(trip_id) ON DELETE SET NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        doc_type VARCHAR(64) NOT NULL,
        title VARCHAR(255) NOT NULL,
        file_path TEXT,
        expiration_date DATE,
        metadata JSONB DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    -- Notifications
    CREATE TABLE IF NOT EXISTS notifications (
        notification_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        type VARCHAR(64) NOT NULL,
        title VARCHAR(255) NOT NULL,
        body TEXT NOT NULL,
        is_read BOOLEAN DEFAULT FALSE,
        payload JSONB DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    -- User Feedback
    CREATE TABLE IF NOT EXISTS user_feedback (
        feedback_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        trip_id VARCHAR(64) REFERENCES trips(trip_id) ON DELETE SET NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        rating INT CHECK (rating >= 1 AND rating <= 5),
        comments TEXT,
        generation_quality_score DOUBLE PRECISION,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    -- Provider Data Provenance
    CREATE TABLE IF NOT EXISTS provider_provenance (
        provenance_id VARCHAR(64) PRIMARY KEY,
        trip_id VARCHAR(64) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        provider_name VARCHAR(64) NOT NULL,
        domain VARCHAR(32) NOT NULL,
        fetch_status VARCHAR(32) NOT NULL,
        latency_ms DOUBLE PRECISION,
        raw_payload_hash VARCHAR(64),
        fetched_at TIMESTAMPTZ DEFAULT NOW(),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP TABLE IF EXISTS provider_provenance CASCADE;
    DROP TABLE IF EXISTS user_feedback CASCADE;
    DROP TABLE IF EXISTS notifications CASCADE;
    DROP TABLE IF EXISTS travel_documents CASCADE;
    DROP TABLE IF EXISTS saved_items CASCADE;
    DROP TABLE IF EXISTS budget_entries CASCADE;
    DROP TABLE IF EXISTS itinerary_items CASCADE;
    DROP TABLE IF EXISTS trip_collaborators CASCADE;
    DROP TABLE IF EXISTS trip_versions CASCADE;
    DROP TABLE IF EXISTS user_preferences CASCADE;
    """)
