"""add ability_display_names and required_buff_groups

Revision ID: 0048
Revises: 0047
Create Date: 2026-07-10
"""

import sqlalchemy as sa

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ability_display_names",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("boss_id", sa.Integer(), sa.ForeignKey("bosses.id"), nullable=False),
        sa.Column("ability_id", sa.Integer(), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("icon", sa.String(200), nullable=True),
        sa.UniqueConstraint("boss_id", "ability_id"),
    )
    buff_groups = op.create_table(
        "required_buff_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("label", sa.String(50), nullable=False),
        sa.Column("ability_ids", sa.JSON(), nullable=False),
    )
    # Seed with the groups previously hardcoded in bot/cogs/buff_check.py:REQUIRED_BUFF_GROUPS,
    # so /check_buffs keeps working exactly as before until an officer edits them in /settings/.
    op.bulk_insert(
        buff_groups,
        [
            {
                "label": "Folio",
                "ability_ids": [1287774, 1287771, 1287772, 1287770],
            },
            {"label": "Vantus", "ability_ids": [1276682]},
        ],
    )


def downgrade() -> None:
    op.drop_table("required_buff_groups")
    op.drop_table("ability_display_names")
