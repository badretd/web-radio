"""Persistent smart catalog shuffle.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_shuffle_configs",
        sa.Column("station_id", sa.Uuid(), sa.ForeignKey("stations.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("horizon_days", sa.Integer(), nullable=False),
        sa.Column("seed", sa.String(64), nullable=False),
        sa.Column("cycle", sa.Integer(), nullable=False),
        sa.Column("remaining_asset_ids", sa.JSON(), nullable=False),
        sa.Column("last_asset_id", sa.String(36)),
        sa.Column("next_starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("publisher_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("catalog_shuffle_configs")
