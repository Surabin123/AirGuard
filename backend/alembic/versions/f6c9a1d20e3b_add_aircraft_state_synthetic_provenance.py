"""add missing aircraft state synthetic provenance column

Revision ID: f6c9a1d20e3b
Revises: e5b2d60c1a9f
"""

from alembic import op
import sqlalchemy as sa

revision = "f6c9a1d20e3b"
down_revision = "e5b2d60c1a9f"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("aircraft_states")}
    if "is_synthetic" not in columns:
        op.add_column(
            "aircraft_states",
            sa.Column("is_synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade():
    # The column may have existed before this revision on installations that
    # created tables from ORM metadata. Preserve that data on downgrade.
    pass
