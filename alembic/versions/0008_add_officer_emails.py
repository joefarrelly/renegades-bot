"""add officer_emails table

Revision ID: 0008
Revises: 0007
Create Date: 2026-06-30
"""

from datetime import datetime

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

SEED_EMAILS = [
    "joefarrelly96@gmail.com",
    "danielpexe@gmail.com",
    "didistupariu30@gmail.com",
    "jakey4england@gmail.com",
]


def upgrade() -> None:
    op.create_table(
        "officer_emails",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(100), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )

    now = datetime.utcnow()
    officer_emails = sa.table(
        "officer_emails",
        sa.column("email", sa.String),
        sa.column("added_at", sa.DateTime),
    )
    op.bulk_insert(
        officer_emails,
        [{"email": e, "added_at": now} for e in SEED_EMAILS],
    )


def downgrade() -> None:
    op.drop_table("officer_emails")
