"""Support auctions held exclusively at the premises."""
from alembic import op
import sqlalchemy as sa


revision = "6d819e4c2b70"
down_revision = "3f7b2c9d1a60"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("auction") as batch:
        batch.add_column(
            sa.Column("is_in_person", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.alter_column("starting_price", existing_type=sa.Numeric(12, 2), nullable=True)
        batch.alter_column("current_price", existing_type=sa.Numeric(12, 2), nullable=True)


def downgrade():
    connection = op.get_bind()
    if connection.execute(
        sa.text("SELECT COUNT(*) FROM auction WHERE is_in_person = :in_person"),
        {"in_person": True},
    ).scalar():
        raise RuntimeError("Delete in-person auctions before downgrading.")
    with op.batch_alter_table("auction") as batch:
        batch.alter_column("starting_price", existing_type=sa.Numeric(12, 2), nullable=False)
        batch.alter_column("current_price", existing_type=sa.Numeric(12, 2), nullable=False)
        batch.drop_column("is_in_person")
