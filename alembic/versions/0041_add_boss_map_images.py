"""move map images from per-window to per-boss, shared across windows

Revision ID: 0041
Revises: 0040
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boss_map_images",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "boss_id",
            sa.Integer(),
            sa.ForeignKey("bosses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column(
            "map_image_id",
            sa.Integer(),
            sa.ForeignKey("boss_map_images.id"),
            nullable=True,
        ),
    )

    # Carry over any already-uploaded window images into the new per-boss table before dropping
    # the old columns, so existing officer-configured maps aren't lost.
    connection = op.get_bind()
    boss_position_windows = sa.table(
        "boss_position_windows",
        sa.column("id", sa.Integer()),
        sa.column("boss_id", sa.Integer()),
        sa.column("map_image", sa.LargeBinary()),
        sa.column("map_image_content_type", sa.String()),
        sa.column("map_image_width", sa.Integer()),
        sa.column("map_image_height", sa.Integer()),
        sa.column("map_image_id", sa.Integer()),
    )
    boss_map_images = sa.table(
        "boss_map_images",
        sa.column("id", sa.Integer()),
        sa.column("boss_id", sa.Integer()),
        sa.column("image", sa.LargeBinary()),
        sa.column("content_type", sa.String()),
        sa.column("width", sa.Integer()),
        sa.column("height", sa.Integer()),
        sa.column("filename", sa.String()),
    )
    existing_windows = connection.execute(
        sa.select(
            boss_position_windows.c.id,
            boss_position_windows.c.boss_id,
            boss_position_windows.c.map_image,
            boss_position_windows.c.map_image_content_type,
            boss_position_windows.c.map_image_width,
            boss_position_windows.c.map_image_height,
        ).where(boss_position_windows.c.map_image.isnot(None))
    ).fetchall()
    for window in existing_windows:
        result = connection.execute(
            boss_map_images.insert()
            .values(
                boss_id=window.boss_id,
                image=window.map_image,
                content_type=window.map_image_content_type,
                width=window.map_image_width,
                height=window.map_image_height,
                filename="uploaded image",
            )
            .returning(boss_map_images.c.id)
        )
        image_id = result.scalar_one()
        connection.execute(
            boss_position_windows.update()
            .where(boss_position_windows.c.id == window.id)
            .values(map_image_id=image_id)
        )

    op.drop_column("boss_position_windows", "map_image")
    op.drop_column("boss_position_windows", "map_image_content_type")
    op.drop_column("boss_position_windows", "map_image_width")
    op.drop_column("boss_position_windows", "map_image_height")


def downgrade() -> None:
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_content_type", sa.String(100), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_width", sa.Integer(), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_height", sa.Integer(), nullable=True),
    )
    op.drop_column("boss_position_windows", "map_image_id")
    op.drop_table("boss_map_images")
