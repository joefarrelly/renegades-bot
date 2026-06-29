"""standalone mounts, remove is_current, add raider_kills

Revision ID: 0002
Revises: 0001
Create Date: 2026-06-29

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Drop kill attendance tables (order matters: child first)
    op.drop_table("boss_kill_attendances")
    op.drop_table("boss_kills")

    # Detach mounts from bosses
    op.drop_constraint("mounts_boss_id_fkey", "mounts", type_="foreignkey")
    op.drop_column("mounts", "boss_id")

    # Remove is_current flags — season string is the source of truth now
    op.drop_column("expansions", "is_current")
    op.drop_column("tiers", "is_current")

    # Simple per-raider per-boss kill tracking
    op.create_table(
        "raider_kills",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("raider_id", sa.Integer(), nullable=False),
        sa.Column("boss_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["raider_id"], ["raiders.id"]),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("raider_id", "boss_id"),
    )


def downgrade() -> None:
    op.drop_table("raider_kills")

    op.add_column(
        "tiers",
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "expansions",
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default="false"),
    )

    op.add_column("mounts", sa.Column("boss_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "mounts_boss_id_fkey", "mounts", "bosses", ["boss_id"], ["id"]
    )

    op.create_table(
        "boss_kills",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("boss_id", sa.Integer(), nullable=False),
        sa.Column(
            "killed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("notes", sa.String(500), nullable=True),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "boss_kill_attendances",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kill_id", sa.Integer(), nullable=False),
        sa.Column("raider_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["kill_id"], ["boss_kills.id"]),
        sa.ForeignKeyConstraint(["raider_id"], ["raiders.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kill_id", "raider_id"),
    )
