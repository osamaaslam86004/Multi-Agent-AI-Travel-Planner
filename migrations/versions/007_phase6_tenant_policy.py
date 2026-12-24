"""Add tenant hard-constraint policy persistence table with lock timeout and RLS.

Revision ID: 007_tenant_policy
Revises: 006_prompt_activation
Create Date: 2026-12-24
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "007_tenant_policy"
down_revision = "006_prompt_activation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_policies (
            tenant_id VARCHAR(64) PRIMARY KEY,
            policy_id VARCHAR(64) NOT NULL,
            policy_data JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        ALTER TABLE tenant_policies ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_policies FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS tenant_iso_tenant_policies ON tenant_policies;
        CREATE POLICY tenant_iso_tenant_policies ON tenant_policies FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("DROP TABLE IF EXISTS tenant_policies CASCADE;")
