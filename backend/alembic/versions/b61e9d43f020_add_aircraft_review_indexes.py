"""Index aircraft review lookups.

Revision ID: b61e9d43f020
Revises: a8d21f9c4b70
"""

import sqlalchemy as sa

from alembic import op

revision = "b61e9d43f020"
down_revision = "a8d21f9c4b70"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "idx_alerts_icao_detected_desc",
        "alerts",
        ["icao24", sa.text("detected_at DESC")],
    )
    op.create_index(
        "idx_assessments_icao_assessed_desc",
        "aircraft_assessments",
        ["icao24", sa.text("assessed_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_assessments_icao_assessed_desc", table_name="aircraft_assessments"
    )
    op.drop_index("idx_alerts_icao_detected_desc", table_name="alerts")
