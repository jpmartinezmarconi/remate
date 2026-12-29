"""Record how many units the winner takes."""
from alembic import op
import sqlalchemy as sa


revision = "a1c4e7f9b2d5"
down_revision = "71e34a98bc20"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("auction_payment", sa.Column("units", sa.Integer(), nullable=True))
    # Sales already paid were charged for every unit.
    op.execute(
        """
        UPDATE auction_payment
        SET units = (
            SELECT auction.quantity FROM auction
            WHERE auction.id = auction_payment.auction_id
        )
        WHERE status = 'paid' AND auction_id IN (
            SELECT id FROM auction WHERE sale_mode = 'units'
        )
        """
    )


def downgrade():
    op.drop_column("auction_payment", "units")
