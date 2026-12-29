"""Allow administrators to block purchases with a reason.

Revision ID: 51b72fa4c980
Revises: 0f72e4b918ca
"""
from alembic import op
import sqlalchemy as sa


revision = "51b72fa4c980"
down_revision = "0f72e4b918ca"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user", sa.Column("purchase_block_reason", sa.String(1000), nullable=True))


def downgrade():
    op.drop_column("user", "purchase_block_reason")
