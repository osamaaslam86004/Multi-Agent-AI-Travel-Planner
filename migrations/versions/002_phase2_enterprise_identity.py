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


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s';")
