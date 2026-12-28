"""Link auction rounds belonging to the same lot."""
from alembic import op
import sqlalchemy as sa


revision = "71e34a98bc20"
down_revision = "2ab7c9d4e810"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("auction", sa.Column("lot_identity_id", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE auction
        SET lot_identity_id = (
            SELECT MIN(previous.id)
            FROM auction AS previous
            WHERE previous.group_id = auction.group_id
              AND previous.lot_number = auction.lot_number
        )
        WHERE lot_number IS NOT NULL AND lot_number <> ''
        """
    )


def downgrade():
    op.drop_column("auction", "lot_identity_id")
