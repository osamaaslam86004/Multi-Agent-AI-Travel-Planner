"""Add adjudication and measured acceptance fields for the 14-day cache gate.

Revision ID: 007_semantic_cache_acceptance_gate
Revises: 006_semantic_cache_schema
"""

from alembic import op

revision = "007_semantic_cache_acceptance_gate"
down_revision = "006_semantic_cache_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE semantic_cache_shadow_telemetry
            ADD COLUMN IF NOT EXISTS adjudicated_correct BOOLEAN,
            ADD COLUMN IF NOT EXISTS unsupported_claim_delta_pct DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS p99_latency_ms DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS token_savings_pct DOUBLE PRECISION;
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_shadow_evaluated_at
            ON semantic_cache_shadow_telemetry (evaluated_at DESC);
        CREATE TABLE IF NOT EXISTS semantic_cache_acceptance_runs (
            run_id BIGSERIAL PRIMARY KEY,
            evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            window_start TIMESTAMPTZ NOT NULL,
            window_end TIMESTAMPTZ NOT NULL,
            pair_count INTEGER NOT NULL,
            adjudicated_pair_count INTEGER NOT NULL,
            precision DOUBLE PRECISION,
            passed BOOLEAN NOT NULL,
            result_json JSONB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_semantic_cache_acceptance_runs_time
            ON semantic_cache_acceptance_runs (evaluated_at DESC);
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX IF EXISTS idx_semantic_cache_acceptance_runs_time;
        DROP TABLE IF EXISTS semantic_cache_acceptance_runs;
        DROP INDEX IF EXISTS idx_semantic_cache_shadow_evaluated_at;
        ALTER TABLE semantic_cache_shadow_telemetry
            DROP COLUMN IF EXISTS adjudicated_correct,
            DROP COLUMN IF EXISTS unsupported_claim_delta_pct,
            DROP COLUMN IF EXISTS p99_latency_ms,
            DROP COLUMN IF EXISTS token_savings_pct;
    """)
