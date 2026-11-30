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

TENANT_TABLES = [
    "user_profiles",
    "users",
    "trips",
    "trip_events",
    "llm_usage",
    "outbox",
    "user_preferences",
    "trip_versions",
    "trip_collaborators",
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

    # 1. Helper Stored Function
    op.execute("""
    CREATE OR REPLACE FUNCTION set_tenant_context(p_tenant_id VARCHAR(64))
    RETURNS void AS $$
    BEGIN
        IF p_tenant_id IS NULL OR trim(p_tenant_id) = '' THEN
            RAISE EXCEPTION 'Tenant context cannot be null or empty';
        END IF;
        PERFORM set_config('app.current_tenant_id', trim(p_tenant_id), true);
    END;
    $$ LANGUAGE plpgsql;
    """)

    # 2. Drop Legacy Policies
    op.execute("""
    DROP POLICY IF EXISTS tenant_isolation_users ON users;
    DROP POLICY IF EXISTS tenant_isolation_trips ON trips;
    DROP POLICY IF EXISTS tenant_isolation_events ON trip_events;
    DROP POLICY IF EXISTS tenant_isolation_usage ON llm_usage;
    DROP POLICY IF EXISTS tenant_isolation_outbox ON outbox;
    DROP POLICY IF EXISTS user_profiles_tenant_isolation ON user_profiles;
    """)

    # 3. Enable + FORCE RLS & Create Strict Policies with USING and WITH CHECK
    for tbl in TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(f"DROP POLICY IF EXISTS tenant_iso_{tbl} ON {tbl};")
        op.execute(f"""
        CREATE POLICY tenant_iso_{tbl} ON {tbl}
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_iso_{tbl} ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")
    op.execute("DROP FUNCTION IF EXISTS set_tenant_context(VARCHAR);")
