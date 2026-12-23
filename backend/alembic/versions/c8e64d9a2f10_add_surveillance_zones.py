"""persist per-operator surveillance zones

Revision ID: c8e64d9a2f10
Revises: b61e9d43f020
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "c8e64d9a2f10"
down_revision = "b61e9d43f020"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("audit_logs", sa.Column("outcome", sa.String(length=16), nullable=False, server_default="SUCCESS"))
    op.add_column("alerts", sa.Column("assigned_to_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_alerts_assigned_to_id", "alerts", ["assigned_to_id"])
    op.create_table(
        "surveillance_zones",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("radius_km", sa.Float(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_surveillance_zones_user_id", "surveillance_zones", ["user_id"])
    op.create_table(
        "system_rule_configuration",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("config_values", JSONB(), nullable=False),
        sa.Column("changed_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "system_rule_configuration_history",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("changed_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("previous_values", JSONB(), nullable=False),
        sa.Column("new_values", JSONB(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "evidence_replay_reviews",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("evidence_replay_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reviewer_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="NEW"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_evidence_replay_reviews_run_id", "evidence_replay_reviews", ["run_id"])
    op.create_index("ix_evidence_replay_reviews_reviewer_id", "evidence_replay_reviews", ["reviewer_id"])
    op.create_index("uq_evidence_replay_review_run_user", "evidence_replay_reviews", ["run_id", "reviewer_id"], unique=True)


def downgrade():
    op.drop_column("audit_logs", "outcome")
    op.drop_index("ix_alerts_assigned_to_id", table_name="alerts")
    op.drop_column("alerts", "assigned_to_id")
    op.drop_index("uq_evidence_replay_review_run_user", table_name="evidence_replay_reviews")
    op.drop_index("ix_evidence_replay_reviews_reviewer_id", table_name="evidence_replay_reviews")
    op.drop_index("ix_evidence_replay_reviews_run_id", table_name="evidence_replay_reviews")
    op.drop_table("evidence_replay_reviews")
    op.drop_table("system_rule_configuration_history")
    op.drop_table("system_rule_configuration")
    op.drop_index("ix_surveillance_zones_user_id", table_name="surveillance_zones")
    op.drop_table("surveillance_zones")
