"""Scheduling drafts and immutable revisions.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schedule_drafts",
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "schedule_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("catalog_version", sa.Integer(), nullable=False),
        sa.Column("covered_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("covered_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("publisher_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("emergency", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("station_id", "revision"),
    )
    op.create_index("ix_schedule_revisions_station_id", "schedule_revisions", ["station_id"])
    op.create_table(
        "schedule_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("schedule_revision_id", sa.Uuid(), sa.ForeignKey("schedule_revisions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("cue_in_ms", sa.Integer(), nullable=False),
        sa.Column("cue_out_ms", sa.Integer(), nullable=False),
        sa.Column("notes", sa.String(1000)),
        sa.Column("asset_snapshot", sa.JSON(), nullable=False),
        sa.UniqueConstraint("schedule_revision_id", "position"),
    )
    op.create_index("ix_schedule_items_schedule_revision_id", "schedule_items", ["schedule_revision_id"])
    op.create_index("ix_schedule_items_asset_id", "schedule_items", ["asset_id"])


def downgrade() -> None:
    op.drop_table("schedule_items")
    op.drop_table("schedule_revisions")
    op.drop_table("schedule_drafts")
