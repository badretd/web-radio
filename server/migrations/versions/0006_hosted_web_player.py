"""Hosted audio and anonymous web player.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("stations", sa.Column("public", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index("ix_stations_public", "stations", ["public"])
    op.add_column("assets", sa.Column("storage_key", sa.String(500)))
    op.create_table(
        "public_playback_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("session_id", sa.String(100), nullable=False),
        sa.Column("event_type", sa.String(30), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="RESTRICT")),
        sa.Column("client_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("position_ms", sa.Integer()),
    )
    for column in ("station_id", "session_id", "event_type", "received_at"):
        op.create_index(f"ix_public_playback_events_{column}", "public_playback_events", [column])


def downgrade() -> None:
    op.drop_table("public_playback_events")
    op.drop_column("assets", "storage_key")
    op.drop_index("ix_stations_public", table_name="stations")
    op.drop_column("stations", "public")
