"""Database Persistence and Row-Level Security for Enterprise Semantic Cache (Phase 6).

Revision ID: 006_semantic_cache_schema
Revises: 005_agent_expansion
Create Date: 2026-12-30 10:00:00.000000
"""

from alembic import op

revision = "006_semantic_cache_schema"
down_revision = "005_agent_expansion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Enable pgvector extension
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # 2. Create tenant_iso_semantic_cache table
    op.execute("""
        CREATE TABLE IF NOT EXISTS tenant_iso_semantic_cache (
            cache_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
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
    op.execute("ALTER TABLE tenant_iso_semantic_cache FORCE ROW LEVEL SECURITY;")

    # Re-runnable for databases where the table predates this migration revision.
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_semantic_cache_policy ON tenant_iso_semantic_cache;"
    )
    op.execute("""
        CREATE POLICY tenant_isolation_semantic_cache_policy ON tenant_iso_semantic_cache
            USING (tenant_id = current_setting('app.current_tenant_id', true))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));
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

    # Keep the HNSW predicate immutable: expiry is enforced in the lookup query,
    # not in a partial-index predicate (clock_timestamp()/now() are volatile).
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_vector_hnsw
        ON tenant_iso_semantic_cache USING hnsw (query_vector vector_cosine_ops);
    """)

    # Privacy-minimized shadow evaluation metrics; raw query text is never persisted.
    op.execute("""
        CREATE TABLE IF NOT EXISTS semantic_cache_shadow_telemetry (
            id BIGSERIAL PRIMARY KEY,
            cache_id VARCHAR(64) NOT NULL,
            tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
            user_id VARCHAR(64) NOT NULL,
            query_fingerprint VARCHAR(64) NOT NULL,
            cosine_similarity_score DOUBLE PRECISION NOT NULL,
            claim_parity_score DOUBLE PRECISION NOT NULL,
            text_similarity_score DOUBLE PRECISION NOT NULL,
            latency_saved_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
            token_cost_saved_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
            evaluated_at TIMESTAMPTZ NOT NULL,
            pass_14day_benchmark BOOLEAN NOT NULL
        );
    """)
    op.execute("ALTER TABLE semantic_cache_shadow_telemetry ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE semantic_cache_shadow_telemetry FORCE ROW LEVEL SECURITY;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_semantic_cache_telemetry_policy "
        "ON semantic_cache_shadow_telemetry;"
    )
    op.execute("""
        CREATE POLICY tenant_isolation_semantic_cache_telemetry_policy
        ON semantic_cache_shadow_telemetry
        USING (tenant_id = current_setting('app.current_tenant_id', true))
        WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_shadow_telemetry_tenant_time
        ON semantic_cache_shadow_telemetry (tenant_id, evaluated_at DESC);
    """)


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_semantic_cache_telemetry_policy ON semantic_cache_shadow_telemetry;"
    )
    op.execute("DROP TABLE IF EXISTS semantic_cache_shadow_telemetry;")
    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation_semantic_cache_policy ON tenant_iso_semantic_cache;"
    )
    op.execute("DROP TABLE IF EXISTS tenant_iso_semantic_cache;")
