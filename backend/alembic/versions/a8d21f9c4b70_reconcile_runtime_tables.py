"""reconcile runtime tables missing from the historical migration chain

Revision ID: a8d21f9c4b70
Revises: f6c9a1d20e3b
"""

from alembic import op
import sqlalchemy as sa

from app.core.database import Base
import app.models  # noqa: F401 - register ORM tables with Base.metadata

revision = "a8d21f9c4b70"
down_revision = "f6c9a1d20e3b"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    # Historical migrations omitted these tables. checkfirst preserves any
    # installations that created them previously from ORM metadata.
    for name in ("flight_routes", "analyst_notes", "watchlist_items", "alert_transitions"):
        Base.metadata.tables[name].create(bind, checkfirst=True)
    columns = {column["name"] for column in sa.inspect(bind).get_columns("alerts")}
    if "status" not in columns:
        op.add_column("alerts", sa.Column("status", sa.String(20), nullable=False, server_default="NEW"))
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("alerts")}
    if "ix_alerts_status" not in indexes:
        op.create_index("ix_alerts_status", "alerts", ["status"])


def downgrade():
    # These objects may predate this revision in existing installations, so
    # removing them here could destroy user data.
    pass
