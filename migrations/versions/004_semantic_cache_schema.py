"""Database Persistence and Row-Level Security for Enterprise Semantic Cache (Phase 6).

Revision ID: 004_semantic_cache_schema
Revises: 003_database_persistence_and_data_lifecycle
Create Date: 2026-12-30 10:00:00.000000
"""

from alembic import op

revision = "004_semantic_cache_schema"
down_revision = "003_database_persistence_and_data_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Enable pgvector extension
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # 2. Create tenant_iso_semantic_cache table
    op.execute("""
        CREATE TABLE IF NOT EXISTS tenant_iso_semantic_cache (
            cache_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            user_id VARCHAR(64) NOT NULL,
            preference_hash VARCHAR(64) NOT NULL,
            prompt_version_id VARCHAR(32) NOT NULL,
            destination_geohash VARCHAR(12) NOT NULL DEFAULT 'global',
            query_text TEXT NOT NULL,
            query_vector vector(1536) NOT NULL,
            response_json JSONB NOT NULL,
            min_expires_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
    """)

    # 3. Enable PostgreSQL Row-Level Security
    op.execute("ALTER TABLE tenant_iso_semantic_cache ENABLE ROW LEVEL SECURITY;")

    # 4. Create RLS Isolation Policy
    op.execute("""
        CREATE POLICY tenant_isolation_semantic_cache_policy ON tenant_iso_semantic_cache
            USING (tenant_id = current_setting('app.current_tenant_id', true));
    """)

    # 5. Create Scoped Indices
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_lookup
        ON tenant_iso_semantic_cache (tenant_id, user_id, preference_hash, prompt_version_id);
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_expiry
        ON tenant_iso_semantic_cache (min_expires_at);
    """)


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_semantic_cache_policy ON tenant_iso_semantic_cache;"
    )
    op.execute("DROP TABLE IF EXISTS tenant_iso_semantic_cache;")
