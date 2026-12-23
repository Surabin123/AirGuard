"""persist observed surveillance zone transitions

Revision ID: d2a75bc49e11
Revises: c8e64d9a2f10
"""

from alembic import op
import sqlalchemy as sa

revision = "d2a75bc49e11"
down_revision = "c8e64d9a2f10"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "surveillance_zone_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("zone_id", sa.BigInteger(), sa.ForeignKey("surveillance_zones.id", ondelete="CASCADE"), nullable=False),
        sa.Column("icao24", sa.String(length=6), nullable=False),
        sa.Column("kind", sa.String(length=5), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_surveillance_zone_events_zone_id", "surveillance_zone_events", ["zone_id"])


def downgrade():
    op.drop_index("ix_surveillance_zone_events_zone_id", table_name="surveillance_zone_events")
    op.drop_table("surveillance_zone_events")
