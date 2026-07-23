"""dedupe boss_flagged_abilities by ability_id instead of name

Revision ID: 0051
Revises: 0050
Create Date: 2026-07-10
"""

import sqlalchemy as sa

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "boss_flagged_abilities_boss_id_name_kind_key",
        "boss_flagged_abilities",
        type_="unique",
    )
    op.alter_column(
        "boss_flagged_abilities",
        "ability_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.create_unique_constraint(
        "boss_flagged_abilities_boss_id_ability_id_kind_key",
        "boss_flagged_abilities",
        ["boss_id", "ability_id", "kind"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "boss_flagged_abilities_boss_id_ability_id_kind_key",
        "boss_flagged_abilities",
        type_="unique",
    )
    op.alter_column(
        "boss_flagged_abilities",
        "ability_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.create_unique_constraint(
        "boss_flagged_abilities_boss_id_name_kind_key",
        "boss_flagged_abilities",
        ["boss_id", "name", "kind"],
    )
