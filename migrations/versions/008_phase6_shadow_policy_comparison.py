"""Add shadow routing and shadow claim validation comparison tables with RLS and lock timeout.
Revision ID: 008_shadow_policy_comparison
Revises: 007_tenant_policy
Create Date: 2026-12-24
"""

from alembic import op

revision = "008_shadow_policy_comparison"
down_revision = "007_tenant_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute(
        """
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
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("DROP TABLE IF EXISTS ai_shadow_claim_audit CASCADE;")
    op.execute("DROP TABLE IF EXISTS ai_shadow_routing_audit CASCADE;")
