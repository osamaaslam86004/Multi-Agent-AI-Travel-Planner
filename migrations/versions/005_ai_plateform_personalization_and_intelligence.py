"""Consolidated Phase 6 AI platform schema additions.
Fresh-database baseline. All tenant-owned tables enforce strict RLS.
"""

from alembic import op

revision = "005_agent_expansion"
down_revision = "004_trip_lifecycle_workflow_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
        ALTER TABLE user_preferences
            ADD COLUMN IF NOT EXISTS personalization_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS inferred_preferences_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS preference_sources JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS preference_scope VARCHAR(24) NOT NULL DEFAULT 'user',
            ADD COLUMN IF NOT EXISTS preference_confirmed BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS additional_preferences JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS preference_weights JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS preference_expirations JSONB NOT NULL DEFAULT '{}'::jsonb;
        ALTER TABLE user_feedback
            ADD COLUMN IF NOT EXISTS recommendation_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS trip_version_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS feedback_category VARCHAR(48);
        CREATE TABLE IF NOT EXISTS user_preference_audit (
            audit_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            user_id VARCHAR(64) NOT NULL,
            action VARCHAR(24) NOT NULL,
            changed_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        ALTER TABLE user_preference_audit ENABLE ROW LEVEL SECURITY;
        ALTER TABLE user_preference_audit FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_iso_user_preference_audit ON user_preference_audit FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        ALTER TABLE llm_usage
            ADD COLUMN IF NOT EXISTS trip_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS attempt_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS generation_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS event_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS agent_name VARCHAR(96),
            ADD COLUMN IF NOT EXISTS task_name VARCHAR(128),
            ADD COLUMN IF NOT EXISTS prompt_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS prompt_version VARCHAR(96),
            ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(192);
        ALTER TABLE llm_usage
            ADD COLUMN IF NOT EXISTS cache_status VARCHAR(16),
            ADD COLUMN IF NOT EXISTS cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS cache_ttl_seconds INTEGER,
            ADD COLUMN IF NOT EXISTS cache_age_seconds INTEGER,
            ADD COLUMN IF NOT EXISTS cache_scope VARCHAR(32),
            ADD COLUMN IF NOT EXISTS prompt_model_version VARCHAR(96);
        ALTER TABLE provider_provenance
            ADD COLUMN IF NOT EXISTS correlation_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS attempt_id VARCHAR(64),
            ADD COLUMN IF NOT EXISTS event_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS provider_id VARCHAR(96),
            ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS source_url TEXT,
            ADD COLUMN IF NOT EXISTS freshness_seconds INTEGER,
            ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(192);

        CREATE TABLE ai_generation_records (
            generation_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            trip_id VARCHAR(64),
            correlation_id VARCHAR(128) NOT NULL,
            attempt_id VARCHAR(64),
            event_id VARCHAR(128),
            user_id VARCHAR(64),
            agent_id VARCHAR(96),
            agent_name VARCHAR(96) NOT NULL,
            task_type VARCHAR(96),
            task_name VARCHAR(128) NOT NULL,
            provider VARCHAR(64),
            model VARCHAR(96),
            prompt_id VARCHAR(128),
            prompt_version VARCHAR(96),
            output_schema_version VARCHAR(24),
            validation_status VARCHAR(24),
            fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
            fallback_decisions JSONB NOT NULL DEFAULT '[]'::jsonb,
            traceparent VARCHAR(256),
            status VARCHAR(24) NOT NULL,
            input_hash VARCHAR(64),
            output_hash VARCHAR(64),
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            latency_ms DOUBLE PRECISION,
            cost_estimate NUMERIC(14, 8),
            error_code VARCHAR(64),
            idempotency_key VARCHAR(192) NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            completed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE,
            CONSTRAINT uq_ai_generation_tenant_idempotency UNIQUE (tenant_id, idempotency_key)
        );

        CREATE TABLE provider_usage (
            usage_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            trip_id VARCHAR(64),
            correlation_id VARCHAR(128),
            attempt_id VARCHAR(64),
            event_id VARCHAR(128),
            provider_id VARCHAR(96) NOT NULL,
            provider_name VARCHAR(128),
            domain VARCHAR(48) NOT NULL,
            operation VARCHAR(96) NOT NULL,
            outcome VARCHAR(32) NOT NULL,
            latency_ms DOUBLE PRECISION,
            retry_count INTEGER NOT NULL DEFAULT 0,
            pricing_model VARCHAR(32) NOT NULL DEFAULT 'unknown',
            estimated_cost NUMERIC(14, 8),
            actual_cost NUMERIC(14, 8),
            currency VARCHAR(10),
            quality_score DOUBLE PRECISION,
            fetched_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ,
            idempotency_key VARCHAR(192) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE,
            CONSTRAINT uq_provider_usage_tenant_idempotency UNIQUE (tenant_id, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS llm_budget_reservations (
            reservation_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            user_id VARCHAR(64) NOT NULL,
            trip_id VARCHAR(64),
            attempt_id VARCHAR(64),
            agent_id VARCHAR(96) NOT NULL,
            idempotency_key VARCHAR(192) NOT NULL,
            reserved_usd NUMERIC(14, 8) NOT NULL CHECK (reserved_usd >= 0),
            settled_usd NUMERIC(14, 8),
            status VARCHAR(24) NOT NULL DEFAULT 'RESERVED',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            settled_at TIMESTAMPTZ,
            UNIQUE (tenant_id, idempotency_key)
        );
        ALTER TABLE llm_budget_reservations ENABLE ROW LEVEL SECURITY;
        ALTER TABLE llm_budget_reservations FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_iso_llm_budget_reservations ON llm_budget_reservations FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        CREATE TABLE provider_quality_observations (
            observation_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            trip_id VARCHAR(64),
            usage_id VARCHAR(64),
            provider_id VARCHAR(96) NOT NULL,
            domain VARCHAR(48) NOT NULL,
            operation VARCHAR(96) NOT NULL,
            total_score DOUBLE PRECISION NOT NULL CHECK (total_score >= 0 AND total_score <= 1),
            component_scores JSONB NOT NULL DEFAULT '{}'::jsonb,
            reason_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
            evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
            schema_version VARCHAR(24) NOT NULL DEFAULT '1.0',
            observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            idempotency_key VARCHAR(192) NOT NULL,
            FOREIGN KEY (trip_id, tenant_id) REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE,
            FOREIGN KEY (usage_id) REFERENCES provider_usage(usage_id) ON DELETE SET NULL,
            CONSTRAINT uq_provider_quality_tenant_idempotency UNIQUE (tenant_id, idempotency_key)
        );

        ALTER TABLE llm_usage
            ADD CONSTRAINT fk_llm_usage_trip_tenant FOREIGN KEY (trip_id, tenant_id)
                REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE,
            ADD CONSTRAINT fk_llm_usage_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;
        ALTER TABLE ai_generation_records
            ADD CONSTRAINT fk_ai_generation_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;
        ALTER TABLE provider_usage
            ADD CONSTRAINT fk_provider_usage_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;

        CREATE UNIQUE INDEX uq_llm_usage_tenant_idempotency
            ON llm_usage(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
        CREATE UNIQUE INDEX uq_provider_provenance_tenant_idempotency
            ON provider_provenance(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
        CREATE INDEX idx_llm_usage_trip_created ON llm_usage(tenant_id, trip_id, created_at DESC);
        CREATE INDEX idx_llm_usage_generation ON llm_usage(tenant_id, generation_id)
            WHERE generation_id IS NOT NULL;
        CREATE INDEX idx_ai_generation_trip_created ON ai_generation_records(tenant_id, trip_id, created_at DESC);
        CREATE INDEX idx_ai_generation_attempt ON ai_generation_records(tenant_id, attempt_id);
        CREATE INDEX idx_provider_usage_trip_created ON provider_usage(tenant_id, trip_id, created_at DESC);
        CREATE INDEX idx_provider_usage_provider_domain ON provider_usage(tenant_id, provider_id, domain, created_at DESC);
        CREATE INDEX idx_provider_quality_provider_domain ON provider_quality_observations(tenant_id, provider_id, domain, observed_at DESC);

        ALTER TABLE ai_generation_records ENABLE ROW LEVEL SECURITY;
        ALTER TABLE ai_generation_records FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_iso_ai_generation_records ON ai_generation_records
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        ALTER TABLE provider_usage ENABLE ROW LEVEL SECURITY;
        ALTER TABLE provider_usage FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_iso_provider_usage ON provider_usage
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
        ALTER TABLE provider_quality_observations ENABLE ROW LEVEL SECURITY;
        ALTER TABLE provider_quality_observations FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_iso_provider_quality_observations ON provider_quality_observations
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
        DROP POLICY IF EXISTS tenant_iso_provider_quality_observations ON provider_quality_observations;
        DROP POLICY IF EXISTS tenant_iso_provider_usage ON provider_usage;
        DROP POLICY IF EXISTS tenant_iso_ai_generation_records ON ai_generation_records;
        DROP TABLE IF EXISTS llm_budget_reservations;
        DROP TABLE IF EXISTS provider_quality_observations;
        DROP TABLE IF EXISTS provider_usage;
        DROP TABLE IF EXISTS ai_generation_records;
        DROP TABLE IF EXISTS user_preference_audit;
        ALTER TABLE user_feedback
            DROP COLUMN IF EXISTS feedback_category,
            DROP COLUMN IF EXISTS trip_version_id,
            DROP COLUMN IF EXISTS recommendation_id;
        ALTER TABLE user_preferences
            DROP COLUMN IF EXISTS preference_expirations,
            DROP COLUMN IF EXISTS preference_weights,
            DROP COLUMN IF EXISTS additional_preferences,
            DROP COLUMN IF EXISTS preference_confirmed,
            DROP COLUMN IF EXISTS preference_scope,
            DROP COLUMN IF EXISTS preference_sources,
            DROP COLUMN IF EXISTS inferred_preferences_enabled,
            DROP COLUMN IF EXISTS personalization_enabled;
        DROP INDEX IF EXISTS uq_provider_provenance_tenant_idempotency;
        DROP INDEX IF EXISTS uq_llm_usage_tenant_idempotency;
        DROP INDEX IF EXISTS idx_provider_quality_provider_domain;
        DROP INDEX IF EXISTS idx_provider_usage_provider_domain;
        DROP INDEX IF EXISTS idx_provider_usage_trip_created;
        DROP INDEX IF EXISTS idx_ai_generation_attempt;
        DROP INDEX IF EXISTS idx_ai_generation_trip_created;
        DROP INDEX IF EXISTS idx_llm_usage_trip_created;
        DROP INDEX IF EXISTS idx_llm_usage_generation;
        ALTER TABLE llm_usage
            DROP COLUMN IF EXISTS generation_id,
            DROP CONSTRAINT IF EXISTS fk_llm_usage_attempt,
            DROP CONSTRAINT IF EXISTS fk_llm_usage_trip_tenant;
        ALTER TABLE ai_generation_records
            DROP CONSTRAINT IF EXISTS fk_ai_generation_attempt;
        ALTER TABLE provider_usage
            DROP CONSTRAINT IF EXISTS fk_provider_usage_attempt;
        ALTER TABLE provider_provenance
            DROP COLUMN IF EXISTS idempotency_key,
            DROP COLUMN IF EXISTS metadata,
            DROP COLUMN IF EXISTS freshness_seconds,
            DROP COLUMN IF EXISTS source_url,
            DROP COLUMN IF EXISTS expires_at,
            DROP COLUMN IF EXISTS provider_id,
            DROP COLUMN IF EXISTS event_id,
            DROP COLUMN IF EXISTS attempt_id,
            DROP COLUMN IF EXISTS correlation_id;
        ALTER TABLE llm_usage
            DROP COLUMN IF EXISTS idempotency_key,
            DROP COLUMN IF EXISTS prompt_model_version,
            DROP COLUMN IF EXISTS cache_scope,
            DROP COLUMN IF EXISTS cache_age_seconds,
            DROP COLUMN IF EXISTS cache_ttl_seconds,
            DROP COLUMN IF EXISTS cache_hit_tokens,
            DROP COLUMN IF EXISTS cache_status,
            DROP COLUMN IF EXISTS prompt_version,
            DROP COLUMN IF EXISTS prompt_id,
            DROP COLUMN IF EXISTS task_name,
            DROP COLUMN IF EXISTS agent_name,
            DROP COLUMN IF EXISTS event_id,
            DROP COLUMN IF EXISTS attempt_id,
            DROP COLUMN IF EXISTS trip_id;
    """)
