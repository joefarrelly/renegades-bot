"""rename boss_avoidable_abilities to boss_flagged_abilities, add kind

Revision ID: 0031
Revises: 0030
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("boss_avoidable_abilities", "boss_flagged_abilities")
    op.add_column(
        "boss_flagged_abilities",
        sa.Column(
            "kind",
            sa.String(20),
            nullable=False,
            server_default="avoidable_damage",
        ),
    )
    op.drop_constraint(
        "boss_avoidable_abilities_boss_id_name_key",
        "boss_flagged_abilities",
        type_="unique",
    )
    op.create_unique_constraint(
        "boss_flagged_abilities_boss_id_name_kind_key",
        "boss_flagged_abilities",
        ["boss_id", "name", "kind"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "boss_flagged_abilities_boss_id_name_kind_key",
        "boss_flagged_abilities",
        type_="unique",
    )
    op.create_unique_constraint(
        "boss_avoidable_abilities_boss_id_name_key",
        "boss_flagged_abilities",
        ["boss_id", "name"],
    )
    op.drop_column("boss_flagged_abilities", "kind")
    op.rename_table("boss_flagged_abilities", "boss_avoidable_abilities")
