"""Track denied identity verifications.

Revision ID: 0f72e4b918ca
Revises: 8d4a9f6c2b71
"""
from alembic import op
import sqlalchemy as sa


revision = "0f72e4b918ca"
down_revision = "8d4a9f6c2b71"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user",
        sa.Column("identity_denied", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("user", "identity_denied")
