"""Let the private area choose and order the home carousel photos.

Revision ID: a9c3e5f7b1d2
Revises: 51b72fa4c980
"""
from alembic import op
import sqlalchemy as sa


revision = "a9c3e5f7b1d2"
down_revision = "51b72fa4c980"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "auction_image",
        sa.Column("carousel_position", sa.Integer(), nullable=True),
    )


def downgrade():
    op.drop_column("auction_image", "carousel_position")
