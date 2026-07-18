"""Catalog and immutable manifests.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    asset_kind = sa.Enum("music", "voice_drop", "jingle", "other", name="assetkind")
    asset_status = sa.Enum("available", "unavailable", name="assetstatus")
    op.create_table(
        "assets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", asset_kind, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("codec", sa.String(50)),
        sa.Column("sample_rate", sa.Integer()),
        sa.Column("channels", sa.Integer()),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("status", asset_status, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("station_id", "sha256", name="uq_assets_station_sha256"),
    )
    op.create_index("ix_assets_station_id", "assets", ["station_id"])
    op.create_table(
        "catalog_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("publisher_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("station_id", "version"),
    )
    op.create_index("ix_catalog_versions_station_id", "catalog_versions", ["station_id"])
    op.create_table(
        "catalog_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("catalog_version_id", sa.Uuid(), sa.ForeignKey("catalog_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.UniqueConstraint("catalog_version_id", "asset_id"),
        sa.UniqueConstraint("catalog_version_id", "position"),
    )
    op.create_index("ix_catalog_entries_catalog_version_id", "catalog_entries", ["catalog_version_id"])
    op.create_index("ix_catalog_entries_asset_id", "catalog_entries", ["asset_id"])


def downgrade() -> None:
    op.drop_table("catalog_entries")
    op.drop_table("catalog_versions")
    op.drop_table("assets")
