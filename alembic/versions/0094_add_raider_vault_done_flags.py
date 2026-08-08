"""add raiders.vault_mplus_done and raiders.vault_fully_done

Revision ID: 0094
Revises: 0093
Create Date: 2026-08-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0094"
down_revision = "0093"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column(
            "vault_mplus_done",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )
    op.add_column(
        "raiders",
        sa.Column(
            "vault_fully_done",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("raiders", "vault_fully_done")
    op.drop_column("raiders", "vault_mplus_done")
