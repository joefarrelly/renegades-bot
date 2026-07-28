"""add droptimizer_consumable_options, switch preset flask/food/potion to FKs, drop augmentation

Revision ID: 0070
Revises: 0069
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "droptimizer_consumable_options",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.UniqueConstraint("kind", "slug"),
    )

    op.drop_column("droptimizer_consumable_presets", "flask")
    op.drop_column("droptimizer_consumable_presets", "food")
    op.drop_column("droptimizer_consumable_presets", "potion")
    op.drop_column("droptimizer_consumable_presets", "augmentation")

    op.add_column(
        "droptimizer_consumable_presets",
        sa.Column(
            "flask_id",
            sa.Integer(),
            sa.ForeignKey("droptimizer_consumable_options.id"),
            nullable=True,
        ),
    )
    op.add_column(
        "droptimizer_consumable_presets",
        sa.Column(
            "food_id",
            sa.Integer(),
            sa.ForeignKey("droptimizer_consumable_options.id"),
            nullable=True,
        ),
    )
    op.add_column(
        "droptimizer_consumable_presets",
        sa.Column(
            "potion_id",
            sa.Integer(),
            sa.ForeignKey("droptimizer_consumable_options.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_consumable_presets", "potion_id")
    op.drop_column("droptimizer_consumable_presets", "food_id")
    op.drop_column("droptimizer_consumable_presets", "flask_id")

    op.add_column("droptimizer_consumable_presets", sa.Column("flask", sa.String(100)))
    op.add_column("droptimizer_consumable_presets", sa.Column("food", sa.String(100)))
    op.add_column("droptimizer_consumable_presets", sa.Column("potion", sa.String(100)))
    op.add_column(
        "droptimizer_consumable_presets", sa.Column("augmentation", sa.String(100))
    )

    op.drop_table("droptimizer_consumable_options")
