"""Station slugs and playback client attribution.

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    station_columns = {column["name"] for column in inspector.get_columns("stations")}
    if "slug" not in station_columns:
        op.add_column("stations", sa.Column("slug", sa.String(80), nullable=True))
    rows = connection.execute(sa.text("SELECT id, name FROM stations")).fetchall()
    import re
    for station_id, name in rows:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "station"
        current = connection.execute(sa.text("SELECT slug FROM stations WHERE id=:id"), {"id": station_id}).scalar()
        if current is None:
            slug = f"{base}-{str(station_id)[:8]}"
            connection.execute(sa.text("UPDATE stations SET slug=:slug WHERE id=:id"), {"slug": slug, "id": station_id})
    # Do not alter nullability here. SQLite implements that operation by rebuilding
    # the referenced stations table, which fails while foreign keys are enabled.
    # Application writes and the unique index enforce the effective invariant.
    station_indexes = {index["name"] for index in sa.inspect(connection).get_indexes("stations")}
    if "ix_stations_slug" not in station_indexes:
        op.create_index("ix_stations_slug", "stations", ["slug"], unique=True)
    playback_columns = {column["name"] for column in sa.inspect(connection).get_columns("playback_sessions")}
    if "client_type" not in playback_columns:
        op.add_column("playback_sessions", sa.Column("client_type", sa.String(20), nullable=False, server_default="cli"))
    playback_indexes = {index["name"] for index in sa.inspect(connection).get_indexes("playback_sessions")}
    if "ix_playback_sessions_client_type" not in playback_indexes:
        op.create_index("ix_playback_sessions_client_type", "playback_sessions", ["client_type"])


def downgrade() -> None:
    op.drop_index("ix_playback_sessions_client_type", table_name="playback_sessions")
    op.drop_column("playback_sessions", "client_type")
    op.drop_index("ix_stations_slug", table_name="stations")
    op.drop_column("stations", "slug")
