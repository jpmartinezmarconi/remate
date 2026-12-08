"""Store the currency used by each auction.

Revision ID: f1a2b3c4d5e6
Revises: 4f2a9c7d1e63, 6d819e4c2b70
"""
from alembic import op
import sqlalchemy as sa


revision = "f1a2b3c4d5e6"
down_revision = ("4f2a9c7d1e63", "6d819e4c2b70")
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "auction",
        sa.Column("currency", sa.String(length=3), server_default="UYU", nullable=False),
    )


def downgrade():
    op.drop_column("auction", "currency")
