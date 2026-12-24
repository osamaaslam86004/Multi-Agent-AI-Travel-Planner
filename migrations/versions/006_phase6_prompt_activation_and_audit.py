"""Phase 6 Prompt Activation Pointers and Audit History Schema Migration.

Revision ID: 006_phase6_prompt_activation
Revises: 005_agent_expansion
Create Date: 2026-12-24

This migration introduces persistent prompt activation/rollback pointers and tenant override
audit history in PostgreSQL, enforcing strict tenant Row-Level Security (RLS) and lock-timeout rules.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Revision identifiers, used by Alembic.
revision = "006_phase6_prompt_activation"
down_revision = "005_agent_expansion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Lock timeout safety requirement for expand-contract migrations
    op.execute("SET LOCAL lock_timeout = '5s';")

    # 2. Create prompt_active_pointers table
    op.create_table(
        "prompt_active_pointers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.String(length=64), nullable=True, index=True),
        sa.Column(
            "environment",
            sa.String(length=32),
            nullable=False,
            server_default="production",
            index=True,
        ),
        sa.Column("prompt_id", sa.String(length=128), nullable=False, index=True),
        sa.Column("active_revision", sa.String(length=64), nullable=False),
        sa.Column("previous_revision", sa.String(length=64), nullable=True),
        sa.Column("scope", sa.String(length=32), nullable=False, server_default="GLOBAL"),
        sa.Column("is_override", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("updated_by", sa.String(length=128), nullable=False, server_default="system"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "environment", "prompt_id", name="uq_prompt_pointer_tenant_env_id"
        ),
    )

    # 3. Enable RLS and add tenant isolation policy for prompt_active_pointers
    op.execute("ALTER TABLE prompt_active_pointers ENABLE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY tenant_isolation_policy ON prompt_active_pointers
        FOR ALL USING (
            tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true)
        );
        """
    )

    # 4. Create prompt_activation_audit table
    op.create_table(
        "prompt_activation_audit",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.String(length=64), nullable=True, index=True),
        sa.Column(
            "environment",
            sa.String(length=32),
            nullable=False,
            server_default="production",
            index=True,
        ),
        sa.Column("prompt_id", sa.String(length=128), nullable=False, index=True),
        sa.Column("action", sa.String(length=64), nullable=False, index=True),
        sa.Column("from_revision", sa.String(length=64), nullable=True),
        sa.Column("to_revision", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("performed_by", sa.String(length=128), nullable=False),
        sa.Column(
            "performed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    # 5. Enable RLS and add tenant isolation policy for prompt_activation_audit
    op.execute("ALTER TABLE prompt_activation_audit ENABLE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY tenant_isolation_policy ON prompt_activation_audit
        FOR ALL USING (
            tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true)
        );
        """
    )

    # 6. Additional indexes for performant audit queries
    op.create_index(
        "idx_prompt_audit_prompt_tenant",
        "prompt_activation_audit",
        ["prompt_id", "tenant_id", "performed_at"],
    )


def downgrade() -> None:
    # Lock timeout first statement
    op.execute("SET LOCAL lock_timeout = '5s';")

    op.drop_index("idx_prompt_audit_prompt_tenant", table_name="prompt_activation_audit")
    op.execute("DROP POLICY IF EXISTS tenant_isolation_policy ON prompt_activation_audit;")
    op.drop_table("prompt_activation_audit")

    op.execute("DROP POLICY IF EXISTS tenant_isolation_policy ON prompt_active_pointers;")
    op.drop_table("prompt_active_pointers")
