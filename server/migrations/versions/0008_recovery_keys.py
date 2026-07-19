"""Add account recovery keys.

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("recovery_key_hash", sa.String(64), nullable=True))
    op.create_index("ux_users_recovery_key_hash", "users", ["recovery_key_hash"], unique=True)


def downgrade() -> None:
    op.drop_index("ux_users_recovery_key_hash", table_name="users")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("recovery_key_hash")
