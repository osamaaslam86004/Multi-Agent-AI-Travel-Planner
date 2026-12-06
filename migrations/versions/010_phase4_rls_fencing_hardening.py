"""Harden Phase 4 workflow RLS and processed-event tenant keys.
Revision ID: 010_phase4_rls_fencing_hardening
Revises: 009_phase4_workflow_attempts
"""

from collections.abc import Sequence

from alembic import op

revision: str = "010_phase4_rls_fencing_hardening"
down_revision: str | None = "009_phase4_workflow_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("ALTER TABLE trip_workflow_attempts ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE trip_workflow_attempts FORCE ROW LEVEL SECURITY;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts;"
    )
    op.execute("""
        CREATE POLICY tenant_isolation_trip_workflow_attempts ON trip_workflow_attempts
        FOR ALL
        USING (tenant_id = current_setting('app.current_tenant_id', false))
        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
    """)
    op.execute("ALTER TABLE processed_events ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE processed_events FORCE ROW LEVEL SECURITY;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_processed_events ON processed_events;"
    )
    op.execute("""
        CREATE POLICY tenant_isolation_processed_events ON processed_events
        FOR ALL
        USING (tenant_id = current_setting('app.current_tenant_id', false))
        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
    """)
    op.execute(
        "ALTER TABLE processed_events DROP CONSTRAINT IF EXISTS processed_events_pkey;"
    )
    op.execute(
        "ALTER TABLE processed_events ADD CONSTRAINT processed_events_pkey PRIMARY KEY (tenant_id, event_id, consumer_group);"
    )


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    # Restore the exact 009 primary key while retaining its existing FORCE RLS policies.
    op.execute(
        "ALTER TABLE processed_events DROP CONSTRAINT IF EXISTS processed_events_pkey;"
    )
    op.execute(
        "ALTER TABLE processed_events ADD CONSTRAINT processed_events_pkey PRIMARY KEY (event_id, consumer_group);"
    )
