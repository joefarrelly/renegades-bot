"""add role to raiders

Revision ID: 0007
Revises: 0006
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

RANGED_CLASSES = ("Druid", "Mage", "Priest", "Warlock", "Hunter", "Evoker")


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column("role", sa.String(10), nullable=False, server_default="melee"),
    )

    raiders = sa.table("raiders", sa.column("wow_class"), sa.column("role"))
    op.execute(
        raiders.update()
        .where(raiders.c.wow_class.in_(RANGED_CLASSES))
        .values(role="ranged")
    )


def downgrade() -> None:
    op.drop_column("raiders", "role")
