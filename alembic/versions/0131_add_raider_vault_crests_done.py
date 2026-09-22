"""add raiders.vault_crests_done

Revision ID: 0131
Revises: 0130
Create Date: 2026-09-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0131"
down_revision = "0130"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column(
            "vault_crests_done",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("raiders", "vault_crests_done")
