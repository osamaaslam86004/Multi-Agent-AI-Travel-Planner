"""Phase 2 Enterprise Identity & Access Management Schema Migration
Revision ID: 002_phase2_enterprise_identity
Revises: 001_phase2_identity
Create Date: 2026-11-23 13:30:00.000000
"""

from alembic import op

revision = "002_phase2_enterprise_identity"
down_revision = "001_phase2_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    CREATE TABLE IF NOT EXISTS org_invitations (
        token VARCHAR(128) PRIMARY KEY,
        email VARCHAR(255) NOT NULL,
        org_id VARCHAR(64) NOT NULL REFERENCES orgs(org_id) ON DELETE CASCADE,
        role VARCHAR(64) NOT NULL DEFAULT 'member',
        created_by VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        expires_at TIMESTAMPTZ NOT NULL,
        accepted BOOLEAN DEFAULT FALSE
    );
    ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS deletion_requested_at TIMESTAMPTZ;
    ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS deletion_scheduled_at TIMESTAMPTZ;
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    ALTER TABLE user_profiles DROP COLUMN IF EXISTS deletion_scheduled_at;
    ALTER TABLE user_profiles DROP COLUMN IF EXISTS deletion_requested_at;
    DROP TABLE IF EXISTS org_invitations CASCADE;
    """)
