"""initial schema

Revision ID: 0000
Revises:
Create Date: 2026-06-29

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0000"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "expansions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("slug", sa.String(50), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default="false"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_table(
        "tiers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("expansion_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("slug", sa.String(50), nullable=False),
        sa.Column("patch", sa.String(20), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default="false"),
        sa.ForeignKeyConstraint(["expansion_id"], ["expansions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_table(
        "bosses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tier_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False),
        sa.Column("is_final", sa.Boolean(), nullable=False, server_default="false"),
        sa.ForeignKeyConstraint(["tier_id"], ["tiers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "raiders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("character_name", sa.String(50), nullable=False),
        sa.Column("realm_slug", sa.String(50), nullable=False),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("bnet_rank", sa.Integer(), nullable=False, server_default="9"),
        sa.Column("discord_id", sa.String(20), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("character_name"),
        sa.UniqueConstraint("discord_id"),
    )
    op.create_table(
        "mounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("boss_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("drops_per_kill", sa.Integer(), nullable=False, server_default="3"),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "mount_statuses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("raider_id", sa.Integer(), nullable=False),
        sa.Column("mount_id", sa.Integer(), nullable=False),
        sa.Column("wants_mount", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("has_mount", sa.Boolean(), nullable=False, server_default="false"),
        sa.ForeignKeyConstraint(["raider_id"], ["raiders.id"]),
        sa.ForeignKeyConstraint(["mount_id"], ["mounts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("raider_id", "mount_id"),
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


def downgrade() -> None:
    op.drop_table("boss_kill_attendances")
    op.drop_table("boss_kills")
    op.drop_table("mount_statuses")
    op.drop_table("mounts")
    op.drop_table("raiders")
    op.drop_table("bosses")
    op.drop_table("tiers")
    op.drop_table("expansions")
