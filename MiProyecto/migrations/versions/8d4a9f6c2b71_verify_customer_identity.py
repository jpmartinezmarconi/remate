"""Verify new customer emails and approve identity documents.

Revision ID: 8d4a9f6c2b71
Revises: a1c4e7f9b2d5
"""
from alembic import op
import sqlalchemy as sa


revision = "8d4a9f6c2b71"
down_revision = "a1c4e7f9b2d5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column(
        "user", sa.Column("identity_approved", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column(
        "user", sa.Column("verification_email_sent_at", sa.DateTime(timezone=True))
    )
    op.add_column("user", sa.Column("email_verification_nonce", sa.String(64)))


def downgrade():
    op.drop_column("user", "email_verification_nonce")
    op.drop_column("user", "verification_email_sent_at")
    op.drop_column("user", "identity_approved")
    op.drop_column("user", "email_verified")
