"""Phase 3 Runtime-Required Tables Migration
Revision ID: 004b_phase3_runtime_tables
Revises: 004_phase3_domain_expansion
Create Date: 2026-12-02 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "004b_phase3_runtime_tables"
down_revision: str | None = "004_phase3_domain_expansion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    CREATE TABLE IF NOT EXISTS delegated_permissions (
        id VARCHAR(64) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        grantor_user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        delegate_user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        resource_type VARCHAR(64) NOT NULL,
        resource_id VARCHAR(64) NOT NULL,
        permissions JSONB NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS trip_shares (
        id VARCHAR(64) PRIMARY KEY,
        trip_id VARCHAR(64) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        owner_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        grantee_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        permission_level VARCHAR(32) NOT NULL DEFAULT 'read',
        expires_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        UNIQUE(trip_id, grantee_id),
        FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS active_sessions (
        session_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        ip_address VARCHAR(45) NOT NULL,
        user_agent TEXT NOT NULL,
        device_fingerprint VARCHAR(64),
        is_trusted BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        last_active_at TIMESTAMPTZ DEFAULT NOW(),
        expires_at TIMESTAMPTZ NOT NULL
    );

    CREATE TABLE IF NOT EXISTS user_mfa_factors (
        user_id VARCHAR(64) PRIMARY KEY REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        secret_encrypted TEXT NOT NULL,
        backup_codes_encrypted TEXT NOT NULL,
        mfa_type VARCHAR(32) NOT NULL DEFAULT 'totp',
        enabled BOOLEAN DEFAULT FALSE,
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS verified_domains (
        org_id VARCHAR(64) NOT NULL REFERENCES orgs(org_id) ON DELETE CASCADE,
        domain VARCHAR(255) NOT NULL,
        verification_token VARCHAR(128) NOT NULL,
        verified BOOLEAN DEFAULT FALSE,
        verified_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        PRIMARY KEY (org_id, domain)
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_verified_domains_global_verified
        ON verified_domains(domain) WHERE verified = TRUE;

    CREATE TABLE IF NOT EXISTS deletion_cancellation_tokens (
        token_hash VARCHAR(128) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL REFERENCES user_profiles(user_id) ON DELETE CASCADE,
        expires_at TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
    DROP TABLE IF EXISTS deletion_cancellation_tokens CASCADE;
    DROP INDEX IF EXISTS idx_verified_domains_global_verified;
    DROP TABLE IF EXISTS verified_domains CASCADE;
    DROP TABLE IF EXISTS user_mfa_factors CASCADE;
    DROP TABLE IF EXISTS active_sessions CASCADE;
    DROP TABLE IF EXISTS trip_shares CASCADE;
    DROP TABLE IF EXISTS delegated_permissions CASCADE;
    """)
