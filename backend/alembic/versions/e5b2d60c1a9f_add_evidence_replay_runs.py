"""add isolated evidence replay experiments

Revision ID: e5b2d60c1a9f
Revises: d4a8b6c913ef
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "e5b2d60c1a9f"
down_revision = "d4a8b6c913ef"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("evidence_replay_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("icao24", sa.String(6), nullable=False),
        sa.Column("source_kind", sa.String(30), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("experiment_hash", sa.String(64), nullable=False),
        sa.Column("configuration", JSONB(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_evidence_replay_runs_icao24", "evidence_replay_runs", ["icao24"])
    op.create_index("ix_evidence_replay_runs_experiment_hash", "evidence_replay_runs", ["experiment_hash"])


def downgrade():
    op.drop_index("ix_evidence_replay_runs_experiment_hash", table_name="evidence_replay_runs")
    op.drop_index("ix_evidence_replay_runs_icao24", table_name="evidence_replay_runs")
    op.drop_table("evidence_replay_runs")
