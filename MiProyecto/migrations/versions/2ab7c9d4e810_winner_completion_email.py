"""Track delivery of auction winner emails."""
from alembic import op
import sqlalchemy as sa


revision = "2ab7c9d4e810"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "auction_completion_notification",
        sa.Column("winner_sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("auction_completion_notification", "winner_sent_at")
