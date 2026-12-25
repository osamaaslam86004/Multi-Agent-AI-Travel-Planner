"""Consolidated Phase 6 AI platform schema additions.

Fresh-database baseline. All tenant-owned tables enforce strict RLS.
Consolidates AI generation records, LLM usage & budget reservations,
personalization & preference auditing, provider quality observations & provenance,
prompt activation pointers & prompt activation audit, tenant policy hard constraints,
and shadow routing & claim comparison audit schemas under Alembic revision head 005_agent_expansion.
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
        DROP POLICY IF EXISTS tenant_iso_user_preference_audit ON user_preference_audit;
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

        CREATE TABLE IF NOT EXISTS ai_generation_records (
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

        CREATE TABLE IF NOT EXISTS provider_usage (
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
        DROP POLICY IF EXISTS tenant_iso_llm_budget_reservations ON llm_budget_reservations;
        CREATE POLICY tenant_iso_llm_budget_reservations ON llm_budget_reservations FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        CREATE TABLE IF NOT EXISTS provider_quality_observations (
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
            DROP CONSTRAINT IF EXISTS fk_llm_usage_trip_tenant,
            ADD CONSTRAINT fk_llm_usage_trip_tenant FOREIGN KEY (trip_id, tenant_id)
                REFERENCES trips(trip_id, tenant_id) ON DELETE CASCADE,
            DROP CONSTRAINT IF EXISTS fk_llm_usage_attempt,
            ADD CONSTRAINT fk_llm_usage_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;

        ALTER TABLE ai_generation_records
            DROP CONSTRAINT IF EXISTS fk_ai_generation_attempt,
            ADD CONSTRAINT fk_ai_generation_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;

        ALTER TABLE provider_usage
            DROP CONSTRAINT IF EXISTS fk_provider_usage_attempt,
            ADD CONSTRAINT fk_provider_usage_attempt FOREIGN KEY (attempt_id)
                REFERENCES trip_workflow_attempts(attempt_id) ON DELETE SET NULL;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_usage_tenant_idempotency
            ON llm_usage(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS uq_provider_provenance_tenant_idempotency
            ON provider_provenance(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_llm_usage_trip_created ON llm_usage(tenant_id, trip_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_llm_usage_generation ON llm_usage(tenant_id, generation_id)
            WHERE generation_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_ai_generation_trip_created ON ai_generation_records(tenant_id, trip_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_ai_generation_attempt ON ai_generation_records(tenant_id, attempt_id);
        CREATE INDEX IF NOT EXISTS idx_provider_usage_trip_created ON provider_usage(tenant_id, trip_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_provider_usage_provider_domain ON provider_usage(tenant_id, provider_id, domain, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_provider_quality_provider_domain ON provider_quality_observations(tenant_id, provider_id, domain, observed_at DESC);

        ALTER TABLE ai_generation_records ENABLE ROW LEVEL SECURITY;
        ALTER TABLE ai_generation_records FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_ai_generation_records ON ai_generation_records;
        CREATE POLICY tenant_iso_ai_generation_records ON ai_generation_records
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        ALTER TABLE provider_usage ENABLE ROW LEVEL SECURITY;
        ALTER TABLE provider_usage FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_provider_usage ON provider_usage;
        CREATE POLICY tenant_iso_provider_usage ON provider_usage
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        ALTER TABLE provider_quality_observations ENABLE ROW LEVEL SECURITY;
        ALTER TABLE provider_quality_observations FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_provider_quality_observations ON provider_quality_observations;
        CREATE POLICY tenant_iso_provider_quality_observations ON provider_quality_observations
            FOR ALL USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        -- Consolidated Phase 6: Prompt activation pointers and audit history (formerly 006)
        CREATE TABLE IF NOT EXISTS prompt_active_pointers (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id VARCHAR(64),
            environment VARCHAR(32) NOT NULL DEFAULT 'production',
            prompt_id VARCHAR(128) NOT NULL,
            active_revision VARCHAR(64) NOT NULL,
            previous_revision VARCHAR(64),
            scope VARCHAR(32) NOT NULL DEFAULT 'GLOBAL',
            is_override BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_by VARCHAR(128) NOT NULL DEFAULT 'system',
            reason TEXT,
            CONSTRAINT uq_prompt_pointer_tenant_env_id UNIQUE (tenant_id, environment, prompt_id)
        );
        CREATE INDEX IF NOT EXISTS idx_prompt_pointers_tenant ON prompt_active_pointers(tenant_id);
        CREATE INDEX IF NOT EXISTS idx_prompt_pointers_env ON prompt_active_pointers(environment);
        CREATE INDEX IF NOT EXISTS idx_prompt_pointers_prompt ON prompt_active_pointers(prompt_id);

        ALTER TABLE prompt_active_pointers ENABLE ROW LEVEL SECURITY;
        ALTER TABLE prompt_active_pointers FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_prompt_active_pointers ON prompt_active_pointers;
        CREATE POLICY tenant_iso_prompt_active_pointers ON prompt_active_pointers FOR ALL
            USING (tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true))
            WITH CHECK (tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true));

        CREATE TABLE IF NOT EXISTS prompt_activation_audit (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id VARCHAR(64),
            environment VARCHAR(32) NOT NULL DEFAULT 'production',
            prompt_id VARCHAR(128) NOT NULL,
            action VARCHAR(64) NOT NULL,
            from_revision VARCHAR(64),
            to_revision VARCHAR(64) NOT NULL,
            scope VARCHAR(32) NOT NULL,
            performed_by VARCHAR(128) NOT NULL,
            performed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            reason TEXT,
            metadata_json JSONB
        );
        CREATE INDEX IF NOT EXISTS idx_prompt_audit_tenant ON prompt_activation_audit(tenant_id);
        CREATE INDEX IF NOT EXISTS idx_prompt_audit_env ON prompt_activation_audit(environment);
        CREATE INDEX IF NOT EXISTS idx_prompt_audit_prompt ON prompt_activation_audit(prompt_id);
        CREATE INDEX IF NOT EXISTS idx_prompt_audit_action ON prompt_activation_audit(action);
        CREATE INDEX IF NOT EXISTS idx_prompt_audit_prompt_tenant ON prompt_activation_audit(prompt_id, tenant_id, performed_at);

        ALTER TABLE prompt_activation_audit ENABLE ROW LEVEL SECURITY;
        ALTER TABLE prompt_activation_audit FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_prompt_activation_audit ON prompt_activation_audit;
        CREATE POLICY tenant_iso_prompt_activation_audit ON prompt_activation_audit FOR ALL
            USING (tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true))
            WITH CHECK (tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true));

        -- Consolidated Phase 6: Tenant hard-constraint policy persistence (formerly 007)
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

        -- Consolidated Phase 6: Shadow policy comparison audits (formerly 008)
        CREATE TABLE IF NOT EXISTS ai_shadow_routing_audit (
            comparison_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            task_type VARCHAR(96) NOT NULL,
            primary_provider VARCHAR(64) NOT NULL,
            primary_model VARCHAR(96) NOT NULL,
            shadow_provider VARCHAR(64) NOT NULL,
            shadow_model VARCHAR(96) NOT NULL,
            matched BOOLEAN NOT NULL,
            provider_mismatch BOOLEAN NOT NULL,
            model_mismatch BOOLEAN NOT NULL,
            cost_delta_usd NUMERIC(14, 8) NOT NULL DEFAULT 0.0,
            quality_rank_delta INTEGER NOT NULL DEFAULT 0,
            reason_code VARCHAR(64) NOT NULL,
            primary_candidates JSONB NOT NULL DEFAULT '[]'::jsonb,
            shadow_candidates JSONB NOT NULL DEFAULT '[]'::jsonb,
            correlation_id VARCHAR(128),
            attempt_id VARCHAR(64),
            evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        ALTER TABLE ai_shadow_routing_audit ENABLE ROW LEVEL SECURITY;
        ALTER TABLE ai_shadow_routing_audit FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_ai_shadow_routing_audit ON ai_shadow_routing_audit;
        CREATE POLICY tenant_iso_ai_shadow_routing_audit ON ai_shadow_routing_audit FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));

        CREATE TABLE IF NOT EXISTS ai_shadow_claim_audit (
            comparison_id VARCHAR(64) PRIMARY KEY,
            tenant_id VARCHAR(64) NOT NULL,
            claim_id VARCHAR(64) NOT NULL,
            domain VARCHAR(64) NOT NULL,
            primary_status VARCHAR(48) NOT NULL,
            primary_confidence NUMERIC(6, 4) NOT NULL DEFAULT 0.0,
            shadow_status VARCHAR(48) NOT NULL,
            shadow_confidence NUMERIC(6, 4) NOT NULL DEFAULT 0.0,
            matched BOOLEAN NOT NULL,
            status_mismatch BOOLEAN NOT NULL,
            confidence_delta NUMERIC(6, 4) NOT NULL DEFAULT 0.0,
            reason_code VARCHAR(64) NOT NULL,
            claim_text_hash VARCHAR(64) NOT NULL,
            evidence_count INTEGER NOT NULL DEFAULT 0,
            evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        ALTER TABLE ai_shadow_claim_audit ENABLE ROW LEVEL SECURITY;
        ALTER TABLE ai_shadow_claim_audit FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant_iso_ai_shadow_claim_audit ON ai_shadow_claim_audit;
        CREATE POLICY tenant_iso_ai_shadow_claim_audit ON ai_shadow_claim_audit FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', false))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', false));
    """)


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
    op.execute("""
        DROP POLICY IF EXISTS tenant_iso_ai_shadow_claim_audit ON ai_shadow_claim_audit;
        DROP TABLE IF EXISTS ai_shadow_claim_audit CASCADE;

        DROP POLICY IF EXISTS tenant_iso_ai_shadow_routing_audit ON ai_shadow_routing_audit;
        DROP TABLE IF EXISTS ai_shadow_routing_audit CASCADE;

        DROP POLICY IF EXISTS tenant_iso_tenant_policies ON tenant_policies;
        DROP TABLE IF EXISTS tenant_policies CASCADE;

        DROP INDEX IF EXISTS idx_prompt_audit_prompt_tenant;
        DROP INDEX IF EXISTS idx_prompt_audit_action;
        DROP INDEX IF EXISTS idx_prompt_audit_prompt;
        DROP INDEX IF EXISTS idx_prompt_audit_env;
        DROP INDEX IF EXISTS idx_prompt_audit_tenant;
        DROP POLICY IF EXISTS tenant_iso_prompt_activation_audit ON prompt_activation_audit;
        DROP TABLE IF EXISTS prompt_activation_audit CASCADE;

        DROP INDEX IF EXISTS idx_prompt_pointers_prompt;
        DROP INDEX IF EXISTS idx_prompt_pointers_env;
        DROP INDEX IF EXISTS idx_prompt_pointers_tenant;
        DROP POLICY IF EXISTS tenant_iso_prompt_active_pointers ON prompt_active_pointers;
        DROP TABLE IF EXISTS prompt_active_pointers CASCADE;

        DROP POLICY IF EXISTS tenant_iso_provider_quality_observations ON provider_quality_observations;
        DROP POLICY IF EXISTS tenant_iso_provider_usage ON provider_usage;
        DROP POLICY IF EXISTS tenant_iso_ai_generation_records ON ai_generation_records;
        DROP POLICY IF EXISTS tenant_iso_llm_budget_reservations ON llm_budget_reservations;
        DROP POLICY IF EXISTS tenant_iso_user_preference_audit ON user_preference_audit;

        DROP TABLE IF EXISTS llm_budget_reservations CASCADE;
        DROP TABLE IF EXISTS provider_quality_observations CASCADE;
        DROP TABLE IF EXISTS provider_usage CASCADE;
        DROP TABLE IF EXISTS ai_generation_records CASCADE;
        DROP TABLE IF EXISTS user_preference_audit CASCADE;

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
