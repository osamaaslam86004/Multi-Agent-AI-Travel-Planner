"""Consolidated Phase 3 persistence, domain, RLS, retention and index schema.
Fresh-database baseline. Replaces original Phase 3 revisions 003-007.
"""

from alembic import op

revision = "003_database_persistence_and_data_lifecycle"
down_revision = "002_enterprise_identity_schema"
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "user_profiles",
    "trips",
    "trip_events",
    "llm_usage",
    "outbox",
    "user_preferences",
    "trip_versions",
    "trip_collaborators",
    "trip_shares",
    "delegated_permissions",
    "itinerary_items",
    "budget_entries",
    "saved_items",
    "travel_documents",
    "notifications",
    "user_feedback",
    "provider_provenance",
]


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute(
        "\n    CREATE TABLE IF NOT EXISTS tenants (\n        tenant_id VARCHAR(64) PRIMARY KEY,\n        name VARCHAR(255) NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    INSERT INTO tenants (tenant_id, name)\n    VALUES ('default', 'Default Organization Tenant')\n    ON CONFLICT (tenant_id) DO NOTHING;\n    CREATE TABLE IF NOT EXISTS trips (\n        trip_id VARCHAR(64) PRIMARY KEY,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        user_id VARCHAR(64) NOT NULL,\n        correlation_id VARCHAR(128) UNIQUE NOT NULL,\n        user_query TEXT NOT NULL,\n        status VARCHAR(32) NOT NULL DEFAULT 'GATHERING',\n        itinerary TEXT,\n        final_response TEXT,\n        flight_results TEXT,\n        hotel_results TEXT,\n        weather_results TEXT,\n        flight_degraded BOOLEAN DEFAULT FALSE,\n        hotel_degraded BOOLEAN DEFAULT FALSE,\n        weather_degraded BOOLEAN DEFAULT FALSE,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        updated_at TIMESTAMPTZ DEFAULT NOW(),\n        UNIQUE(trip_id, tenant_id)\n    );\n    CREATE TABLE IF NOT EXISTS trip_events (\n        id VARCHAR(64) PRIMARY KEY,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        correlation_id VARCHAR(128) NOT NULL,\n        event_type VARCHAR(128) NOT NULL,\n        payload JSONB NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    CREATE TABLE IF NOT EXISTS llm_usage (\n        id VARCHAR(64) PRIMARY KEY,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        user_id VARCHAR(64) NOT NULL,\n        correlation_id VARCHAR(128) NOT NULL,\n        provider VARCHAR(64) NOT NULL,\n        model VARCHAR(64) NOT NULL,\n        prompt_tokens INT NOT NULL DEFAULT 0,\n        completion_tokens INT NOT NULL DEFAULT 0,\n        total_tokens INT NOT NULL DEFAULT 0,\n        latency_ms REAL NOT NULL DEFAULT 0.0,\n        cost_estimate REAL DEFAULT 0.0,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    CREATE TABLE IF NOT EXISTS outbox (\n        id SERIAL PRIMARY KEY,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        correlation_id VARCHAR(128) NOT NULL,\n        stream_name VARCHAR(128) NOT NULL,\n        event_type VARCHAR(128) NOT NULL,\n        payload JSONB NOT NULL,\n        processed BOOLEAN DEFAULT FALSE,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        processed_at TIMESTAMPTZ\n    );\n    CREATE INDEX IF NOT EXISTS idx_trips_correlation ON trips(correlation_id);\n    CREATE INDEX IF NOT EXISTS idx_trips_tenant_user ON trips(tenant_id, user_id);\n    CREATE INDEX IF NOT EXISTS idx_trip_events_correlation ON trip_events(correlation_id);\n    CREATE INDEX IF NOT EXISTS idx_llm_usage_correlation ON llm_usage(correlation_id);\n    CREATE INDEX IF NOT EXISTS idx_outbox_unprocessed ON outbox(processed, created_at) WHERE processed = FALSE;\n    "
    )
    op.execute(
        "\n    -- User Preferences\n    CREATE TABLE IF NOT EXISTS user_preferences (\n        preference_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        preferred_currency VARCHAR(10) DEFAULT 'USD',\n        preferred_pace VARCHAR(32) DEFAULT 'moderate',\n        budget_tier VARCHAR(32) DEFAULT 'mid_range',\n        dietary_restrictions JSONB DEFAULT '[]'::jsonb,\n        preferred_airlines JSONB DEFAULT '[]'::jsonb,\n        preferred_hotel_chains JSONB DEFAULT '[]'::jsonb,\n        accessibility_needs JSONB DEFAULT '[]'::jsonb,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        updated_at TIMESTAMPTZ DEFAULT NOW(),\n        UNIQUE(user_id)\n    );\n    -- Trip Versions\n    CREATE TABLE IF NOT EXISTS trip_versions (\n        version_id VARCHAR(64) PRIMARY KEY,\n        trip_id VARCHAR(64) NOT NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        version_number INT NOT NULL,\n        snapshot_payload JSONB NOT NULL,\n        change_summary TEXT,\n        created_by VARCHAR(64) NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        UNIQUE(trip_id, version_number),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    -- Trip Collaborators\n    CREATE TABLE IF NOT EXISTS trip_collaborators (\n        trip_id VARCHAR(64) NOT NULL,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        role VARCHAR(32) NOT NULL DEFAULT 'viewer',\n        invited_by VARCHAR(64) NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        PRIMARY KEY (trip_id, user_id),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    -- Itinerary Items\n    CREATE TABLE IF NOT EXISTS itinerary_items (\n        item_id VARCHAR(64) PRIMARY KEY,\n        trip_id VARCHAR(64) NOT NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        day_number INT NOT NULL,\n        sort_order INT NOT NULL,\n        title VARCHAR(255) NOT NULL,\n        description TEXT,\n        category VARCHAR(64) NOT NULL,\n        start_time TIMESTAMPTZ,\n        end_time TIMESTAMPTZ,\n        location_name VARCHAR(255),\n        latitude DOUBLE PRECISION,\n        longitude DOUBLE PRECISION,\n        estimated_cost NUMERIC(12, 2) DEFAULT 0.00,\n        currency VARCHAR(10) DEFAULT 'USD',\n        booking_reference VARCHAR(128),\n        metadata JSONB DEFAULT '{}'::jsonb,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        updated_at TIMESTAMPTZ DEFAULT NOW(),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    -- Budget Entries\n    CREATE TABLE IF NOT EXISTS budget_entries (\n        entry_id VARCHAR(64) PRIMARY KEY,\n        trip_id VARCHAR(64) NOT NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        category VARCHAR(64) NOT NULL,\n        allocated_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,\n        actual_amount NUMERIC(12, 2) DEFAULT 0.00,\n        currency VARCHAR(10) DEFAULT 'USD',\n        notes TEXT,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        updated_at TIMESTAMPTZ DEFAULT NOW(),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    -- Saved Items\n    CREATE TABLE IF NOT EXISTS saved_items (\n        saved_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        item_type VARCHAR(64) NOT NULL,\n        title VARCHAR(255) NOT NULL,\n        payload JSONB NOT NULL,\n        tags JSONB DEFAULT '[]'::jsonb,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    -- Travel Documents\n    CREATE TABLE IF NOT EXISTS travel_documents (\n        doc_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        trip_id VARCHAR(64) REFERENCES trips(trip_id) ON DELETE SET NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        doc_type VARCHAR(64) NOT NULL,\n        title VARCHAR(255) NOT NULL,\n        file_path TEXT,\n        expiration_date DATE,\n        metadata JSONB DEFAULT '{}'::jsonb,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    -- Notifications\n    CREATE TABLE IF NOT EXISTS notifications (\n        notification_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        type VARCHAR(64) NOT NULL,\n        title VARCHAR(255) NOT NULL,\n        body TEXT NOT NULL,\n        is_read BOOLEAN DEFAULT FALSE,\n        payload JSONB DEFAULT '{}'::jsonb,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    -- User Feedback\n    CREATE TABLE IF NOT EXISTS user_feedback (\n        feedback_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        trip_id VARCHAR(64) REFERENCES trips(trip_id) ON DELETE SET NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        rating INT CHECK (rating >= 1 AND rating <= 5),\n        comments TEXT,\n        generation_quality_score DOUBLE PRECISION,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    -- Provider Data Provenance\n    CREATE TABLE IF NOT EXISTS provider_provenance (\n        provenance_id VARCHAR(64) PRIMARY KEY,\n        trip_id VARCHAR(64) NOT NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        provider_name VARCHAR(64) NOT NULL,\n        domain VARCHAR(32) NOT NULL,\n        fetch_status VARCHAR(32) NOT NULL,\n        latency_ms DOUBLE PRECISION,\n        raw_payload_hash VARCHAR(64),\n        fetched_at TIMESTAMPTZ DEFAULT NOW(),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    "
    )
    op.execute(
        "\n    CREATE TABLE IF NOT EXISTS delegated_permissions (\n        id VARCHAR(64) PRIMARY KEY,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        grantor_user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        delegate_user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        resource_type VARCHAR(64) NOT NULL,\n        resource_id VARCHAR(64) NOT NULL,\n        permissions JSONB NOT NULL,\n        expires_at TIMESTAMPTZ NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    CREATE TABLE IF NOT EXISTS trip_shares (\n        id VARCHAR(64) PRIMARY KEY,\n        trip_id VARCHAR(64) NOT NULL,\n        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',\n        owner_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        grantee_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        permission_level VARCHAR(32) NOT NULL DEFAULT 'read',\n        expires_at TIMESTAMPTZ,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        UNIQUE(trip_id, grantee_id),\n        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE\n    );\n    CREATE TABLE IF NOT EXISTS active_sessions (\n        session_id VARCHAR(64) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        ip_address VARCHAR(45) NOT NULL,\n        user_agent TEXT NOT NULL,\n        device_fingerprint VARCHAR(64),\n        is_trusted BOOLEAN DEFAULT FALSE,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        last_active_at TIMESTAMPTZ DEFAULT NOW(),\n        expires_at TIMESTAMPTZ NOT NULL\n    );\n    CREATE TABLE IF NOT EXISTS user_mfa_factors (\n        user_id VARCHAR(64) PRIMARY KEY REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        secret_encrypted TEXT NOT NULL,\n        backup_codes_encrypted TEXT NOT NULL,\n        mfa_type VARCHAR(32) NOT NULL DEFAULT 'totp',\n        enabled BOOLEAN DEFAULT FALSE,\n        updated_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    CREATE TABLE IF NOT EXISTS verified_domains (\n        org_id VARCHAR(64) NOT NULL REFERENCES orgs(org_id) ON DELETE CASCADE,\n        domain VARCHAR(255) NOT NULL,\n        verification_token VARCHAR(128) NOT NULL,\n        verified BOOLEAN DEFAULT FALSE,\n        verified_at TIMESTAMPTZ,\n        created_at TIMESTAMPTZ DEFAULT NOW(),\n        PRIMARY KEY (org_id, domain)\n    );\n    CREATE UNIQUE INDEX IF NOT EXISTS idx_verified_domains_global_verified\n        ON verified_domains(domain) WHERE verified = TRUE;\n    CREATE TABLE IF NOT EXISTS deletion_cancellation_tokens (\n        token_hash VARCHAR(128) PRIMARY KEY,\n        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,\n        expires_at TIMESTAMPTZ NOT NULL,\n        created_at TIMESTAMPTZ DEFAULT NOW()\n    );\n    "
    )
    op.execute(
        "\n    CREATE OR REPLACE FUNCTION set_tenant_context(p_tenant_id VARCHAR(64))\n    RETURNS void AS $$\n    BEGIN\n        IF p_tenant_id IS NULL OR trim(p_tenant_id) = '' THEN\n            RAISE EXCEPTION 'Tenant context cannot be null or empty';\n        END IF;\n        PERFORM set_config('app.current_tenant_id', trim(p_tenant_id), true);\n    END;\n    $$ LANGUAGE plpgsql;\n    "
    )
    op.execute(
        "\n    DROP POLICY IF EXISTS tenant_isolation_trips ON trips;\n    DROP POLICY IF EXISTS tenant_isolation_events ON trip_events;\n    DROP POLICY IF EXISTS tenant_isolation_usage ON llm_usage;\n    DROP POLICY IF EXISTS tenant_isolation_outbox ON outbox;\n    DROP POLICY IF EXISTS user_profiles_tenant_isolation ON user_profiles;\n    "
    )
    for tbl in TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(f"DROP POLICY IF EXISTS tenant_iso_{tbl} ON {tbl};")
        op.execute(
            f"\n        CREATE POLICY tenant_iso_{tbl} ON {tbl}\n            USING (tenant_id = current_setting('app.current_tenant_id', false))\n            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));\n        "
        )
    op.execute("ALTER TABLE trips ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;")
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_outbox_processed_at ON outbox(processed, processed_at) WHERE processed = TRUE;
    CREATE INDEX IF NOT EXISTS idx_trip_events_created_at ON trip_events(created_at);
    CREATE INDEX IF NOT EXISTS idx_trips_status_updated_at ON trips(status, updated_at);
    CREATE INDEX IF NOT EXISTS idx_user_profiles_pending_deletion ON user_profiles(status, deletion_scheduled_at) WHERE status = 'pending_deletion';
    CREATE INDEX IF NOT EXISTS idx_active_sessions_expires_at ON active_sessions(expires_at);
    CREATE INDEX IF NOT EXISTS idx_trips_tenant_user_status ON trips(tenant_id, user_id, status);
    CREATE INDEX IF NOT EXISTS idx_itinerary_items_trip_day ON itinerary_items(trip_id, day_number, sort_order);
    CREATE INDEX IF NOT EXISTS idx_budget_entries_trip ON budget_entries(trip_id, category);
    CREATE INDEX IF NOT EXISTS idx_notifications_user_unread ON notifications(user_id, is_read) WHERE is_read = FALSE;
    CREATE INDEX IF NOT EXISTS idx_provider_provenance_trip ON provider_provenance(trip_id, domain);
    DROP INDEX IF EXISTS idx_trips_tenant_user;
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DO $$ DECLARE t TEXT; BEGIN
      FOREACH t IN ARRAY ARRAY['user_profiles','trips','trip_events','llm_usage','outbox','user_preferences','trip_versions','trip_collaborators','trip_shares','delegated_permissions','itinerary_items','budget_entries','saved_items','travel_documents','notifications','user_feedback','provider_provenance'] LOOP
        EXECUTE format('DROP POLICY IF EXISTS tenant_iso_%I ON %I', t, t);
        EXECUTE format('ALTER TABLE %I NO FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
      END LOOP;
    END $$;
    DROP FUNCTION IF EXISTS set_tenant_context(VARCHAR);
    DROP TABLE IF EXISTS deletion_cancellation_tokens CASCADE;
    DROP TABLE IF EXISTS verified_domains CASCADE;
    DROP TABLE IF EXISTS user_mfa_factors CASCADE;
    DROP TABLE IF EXISTS active_sessions CASCADE;
    DROP TABLE IF EXISTS trip_shares CASCADE;
    DROP TABLE IF EXISTS delegated_permissions CASCADE;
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
    DROP TABLE IF EXISTS outbox CASCADE;
    DROP TABLE IF EXISTS llm_usage CASCADE;
    DROP TABLE IF EXISTS trip_events CASCADE;
    DROP TABLE IF EXISTS trips CASCADE;
    DROP TABLE IF EXISTS tenants CASCADE;
    """)
