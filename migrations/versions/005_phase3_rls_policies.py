"""Phase 3 Row-Level Security Policies Migration
Revision ID: 005_phase3_rls_policies
Revises: 004_phase3_domain_expansion
Create Date: 2026-11-27 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "005_phase3_rls_policies"
down_revision: str | None = "004_phase3_domain_expansion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    -- Secure Tenant Context Helper Function
    CREATE OR REPLACE FUNCTION set_tenant_context(p_tenant_id VARCHAR(64))
    RETURNS void AS $$
    BEGIN
        IF p_tenant_id IS NULL OR p_tenant_id = '' THEN
            RAISE EXCEPTION 'Tenant context cannot be null or empty';
        END IF;
        PERFORM set_config('app.current_tenant_id', p_tenant_id, true);
    END;
    $$ LANGUAGE plpgsql;

    -- Enable RLS across tenant-owned tables
    ALTER TABLE user_profiles ENABLE ROW LEVEL SECURITY;
    ALTER TABLE users ENABLE ROW LEVEL SECURITY;
    ALTER TABLE trips ENABLE ROW LEVEL SECURITY;
    ALTER TABLE trip_events ENABLE ROW LEVEL SECURITY;
    ALTER TABLE llm_usage ENABLE ROW LEVEL SECURITY;
    ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
    ALTER TABLE user_preferences ENABLE ROW LEVEL SECURITY;
    ALTER TABLE trip_versions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE trip_collaborators ENABLE ROW LEVEL SECURITY;
    ALTER TABLE itinerary_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE budget_entries ENABLE ROW LEVEL SECURITY;
    ALTER TABLE saved_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE travel_documents ENABLE ROW LEVEL SECURITY;
    ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
    ALTER TABLE user_feedback ENABLE ROW LEVEL SECURITY;
    ALTER TABLE provider_provenance ENABLE ROW LEVEL SECURITY;

    -- Drop legacy policies if present
    DROP POLICY IF EXISTS tenant_isolation_users ON users;
    DROP POLICY IF EXISTS tenant_isolation_trips ON trips;
    DROP POLICY IF EXISTS tenant_isolation_events ON trip_events;
    DROP POLICY IF EXISTS tenant_isolation_usage ON llm_usage;
    DROP POLICY IF EXISTS tenant_isolation_outbox ON outbox;

    -- Strict Tenant Policies (Fail closed if app.current_tenant_id is unconfigured or mismatched)
    CREATE POLICY tenant_iso_users ON users
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_user_profiles ON user_profiles
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_trips ON trips
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_trip_events ON trip_events
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_llm_usage ON llm_usage
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_outbox ON outbox
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_user_prefs ON user_preferences
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_trip_versions ON trip_versions
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_trip_collaborators ON trip_collaborators
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_itinerary_items ON itinerary_items
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_budget_entries ON budget_entries
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_saved_items ON saved_items
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_travel_documents ON travel_documents
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_notifications ON notifications
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_user_feedback ON user_feedback
        USING (tenant_id = current_setting('app.current_tenant_id', false));

    CREATE POLICY tenant_iso_provider_provenance ON provider_provenance
        USING (tenant_id = current_setting('app.current_tenant_id', false));
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP POLICY IF EXISTS tenant_iso_provider_provenance ON provider_provenance;
    DROP POLICY IF EXISTS tenant_iso_user_feedback ON user_feedback;
    DROP POLICY IF EXISTS tenant_iso_notifications ON notifications;
    DROP POLICY IF EXISTS tenant_iso_travel_documents ON travel_documents;
    DROP POLICY IF EXISTS tenant_iso_saved_items ON saved_items;
    DROP POLICY IF EXISTS tenant_iso_budget_entries ON budget_entries;
    DROP POLICY IF EXISTS tenant_iso_itinerary_items ON itinerary_items;
    DROP POLICY IF EXISTS tenant_iso_trip_collaborators ON trip_collaborators;
    DROP POLICY IF EXISTS tenant_iso_trip_versions ON trip_versions;
    DROP POLICY IF EXISTS tenant_iso_user_prefs ON user_preferences;
    DROP POLICY IF EXISTS tenant_iso_outbox ON outbox;
    DROP POLICY IF EXISTS tenant_iso_llm_usage ON llm_usage;
    DROP POLICY IF EXISTS tenant_iso_trip_events ON trip_events;
    DROP POLICY IF EXISTS tenant_iso_trips ON trips;
    DROP POLICY IF EXISTS tenant_iso_user_profiles ON user_profiles;
    DROP POLICY IF EXISTS tenant_iso_users ON users;

    DROP FUNCTION IF EXISTS set_tenant_context(VARCHAR);
    """)
