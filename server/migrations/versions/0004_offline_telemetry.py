"""Offline mode and telemetry. Revision ID: 0004, Revises: 0003."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("playback_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("device_id", sa.Uuid(), sa.ForeignKey("devices.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("app_version", sa.String(50), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("last_event_at", sa.DateTime(timezone=True)))
    for column in ("station_id", "user_id", "device_id", "last_event_at"):
        op.create_index(f"ix_playback_sessions_{column}", "playback_sessions", [column])
    op.create_table("playback_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("playback_session_id", sa.Uuid(), sa.ForeignKey("playback_sessions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event_type", sa.String(30), nullable=False), sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("client_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("schedule_revision_id", sa.Uuid(), sa.ForeignKey("schedule_revisions.id", ondelete="RESTRICT")),
        sa.Column("schedule_item_id", sa.Uuid(), sa.ForeignKey("schedule_items.id", ondelete="RESTRICT")),
        sa.Column("position_ms", sa.Integer()), sa.Column("details", sa.JSON(), nullable=False),
        sa.UniqueConstraint("playback_session_id", "sequence"))
    for column in ("playback_session_id", "station_id", "user_id", "event_type"):
        op.create_index(f"ix_playback_events_{column}", "playback_events", [column])
    op.create_index("ix_playback_events_station_received", "playback_events", ["station_id", "received_at"])


def downgrade() -> None:
    op.drop_table("playback_events")
    op.drop_table("playback_sessions")
