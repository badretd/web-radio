"""Add stable anonymous public listener identity.

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("public_playback_events", sa.Column("listener_id", sa.String(100), nullable=True))
    op.create_index("ix_public_playback_events_listener_id", "public_playback_events",
                    ["listener_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_public_playback_events_listener_id", table_name="public_playback_events")
    with op.batch_alter_table("public_playback_events") as batch:
        batch.drop_column("listener_id")
